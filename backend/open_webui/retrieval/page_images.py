"""PDF page image rendering, caching, and retrieval-time image injection."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path

from open_webui.env import DATA_DIR

log = logging.getLogger(__name__)

PAGE_IMAGE_SUFFIX = '.jpg'
_SAFE_FILE_ID = re.compile(r'^[A-Za-z0-9_-]{1,128}$')
_QUALITY = {'optimize': True}


class PageOutOfRangeError(ValueError):
    pass


def is_pdf_file(filename: str | None, content_type: str | None = None) -> bool:
    content_type = (content_type or '').lower().split(';', 1)[0].strip()
    return content_type == 'application/pdf' or (filename or '').lower().endswith('.pdf')


def _page_image_root() -> Path:
    return Path(DATA_DIR) / 'page_images'


def _file_cache_dir(file_id: str) -> Path:
    directory = (
        file_id
        if _SAFE_FILE_ID.fullmatch(file_id or '')
        else f'h_{hashlib.sha256((file_id or "").encode()).hexdigest()}'
    )
    return _page_image_root() / directory


def get_page_image_path(file_id: str, page: int, max_width: int, quality: int) -> Path:
    if not isinstance(page, int) or isinstance(page, bool) or page < 0:
        raise PageOutOfRangeError('Page index must be a non-negative integer.')
    return _file_cache_dir(file_id) / f'{page}_{max_width}_{quality}{PAGE_IMAGE_SUFFIX}'


def get_cached_page_image(file_id: str, page: int, max_width: int, quality: int) -> bytes | None:
    path = get_page_image_path(file_id, page, max_width, quality)
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f'.{path.name}.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as temp_file:
            temp_file.write(data)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def render_page_image(file_path: str, page: int, max_width: int = 1280, quality: int = 78) -> bytes:
    """Render one 0-based PDF page to a width-limited JPEG."""
    import pypdfium2 as pdfium
    from PIL import Image

    document = pdfium.PdfDocument(str(file_path))
    page_object = None
    bitmap = None
    try:
        if not isinstance(page, int) or isinstance(page, bool) or page < 0 or page >= len(document):
            raise PageOutOfRangeError(f'Page {page} is outside the document.')
        page_object = document[page]
        width, _ = page_object.get_size()
        if not width or width <= 0:
            raise ValueError('PDF page has no valid dimensions.')
        scale = min(3.0, max_width / width)
        bitmap = page_object.render(scale=scale)
        image = bitmap.to_pil().convert('RGB')
        if image.width > max_width:
            height = max(1, round(image.height * max_width / image.width))
            image = image.resize((max_width, height), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.save(output, format='JPEG', quality=quality, **_QUALITY)
        return output.getvalue()
    finally:
        if bitmap is not None:
            bitmap.close()
        if page_object is not None:
            page_object.close()
        document.close()


def get_or_render_page_image(
    file_id: str,
    file_path: str,
    page: int,
    max_width: int = 1280,
    quality: int = 78,
) -> bytes:
    cached = get_cached_page_image(file_id, page, max_width, quality)
    if cached is not None:
        return cached
    image_bytes = render_page_image(file_path, page, max_width=max_width, quality=quality)
    _write_atomic(get_page_image_path(file_id, page, max_width, quality), image_bytes)
    return image_bytes


def delete_file_page_images(file_id: str) -> None:
    try:
        shutil.rmtree(_file_cache_dir(file_id), ignore_errors=True)
    except Exception as e:
        log.warning('Failed to delete page images for file %s: %s', file_id, e)


def delete_all_page_images() -> None:
    try:
        shutil.rmtree(_page_image_root(), ignore_errors=True)
    except Exception as e:
        log.warning('Failed to delete page image cache: %s', e)


def _summary_path(file_id: str, cache_key: str) -> Path:
    name = hashlib.sha256(cache_key.encode()).hexdigest()
    return _file_cache_dir(file_id) / 'summaries' / f'{name}.txt'


def get_cached_page_summary(file_id: str, cache_key: str) -> str | None:
    path = _summary_path(file_id, cache_key)
    try:
        return path.read_text(encoding='utf-8') if path.is_file() else None
    except OSError:
        return None


def save_cached_page_summary(file_id: str, cache_key: str, summary: str) -> None:
    try:
        _write_atomic(_summary_path(file_id, cache_key), summary.encode('utf-8'))
    except OSError as e:
        log.warning('Failed to cache page summary for file %s: %s', file_id, e)


def model_supports_vision(model: dict | None) -> bool:
    info = (model or {}).get('info') or {}
    meta = info.get('meta') or {}
    capabilities = meta.get('capabilities') or {}
    return bool(capabilities.get('vision', True))


def _coerce_page(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def collect_page_candidates(sources: list, pages_mode: str) -> list[tuple[str, int, str]]:
    """Return unique (file_id, 0-based page, file name) candidates in retrieval order."""
    candidates = []
    seen = set()
    for source in sources or []:
        documents = source.get('document') or []
        metadatas = source.get('metadata') or []
        for index in range(len(documents)):
            metadata = metadatas[index] if index < len(metadatas) else None
            if not isinstance(metadata, dict) or metadata.get('external'):
                continue
            if pages_mode == 'scanned' and not metadata.get('page_image'):
                continue
            file_id = metadata.get('file_id')
            page = _coerce_page(metadata.get('page'))
            if not isinstance(file_id, str) or not file_id or page is None:
                continue
            key = (file_id, page)
            if key in seen:
                continue
            seen.add(key)
            name = metadata.get('name') or metadata.get('source') or file_id
            candidates.append((file_id, page, str(name)))
    return candidates


async def _user_can_read_file(file, user) -> bool:
    from open_webui.utils.access_control.files import has_access_to_file

    if file.user_id == user.id or user.role == 'admin':
        return True
    return await has_access_to_file(file.id, 'read', user)


def _append_page_parts(message: dict, parts: list[dict]) -> None:
    content = message.get('content')
    if isinstance(content, list):
        content = list(content)
    elif isinstance(content, str) and content:
        content = [{'type': 'text', 'text': content}]
    else:
        content = []
    content.extend(parts)
    message['content'] = content


async def _get_readable_pdf_file(file_id: str, file_cache: dict, user):
    if file_id not in file_cache:
        from open_webui.models.files import Files

        file_cache[file_id] = await Files.get_file_by_id(file_id, content=False)
    file = file_cache[file_id]
    if not file or not file.path or not is_pdf_file(file.filename, (file.meta or {}).get('content_type')):
        return None
    if not await _user_can_read_file(file, user):
        return None
    return file


async def _load_page_data_url(file, page: int, max_width: int, quality: int) -> str:
    from open_webui.storage.provider import Storage

    local_path = await asyncio.to_thread(Storage.get_file, file.path)
    image_bytes = await asyncio.to_thread(
        get_or_render_page_image,
        file.id,
        local_path,
        page,
        max_width,
        quality,
    )
    return f'data:image/jpeg;base64,{base64.b64encode(image_bytes).decode("ascii")}'


async def inject_retrieved_page_images(form_data: dict, sources: list, model: dict, user) -> dict:
    """Attach cached/rendered page images for retrieved source pages to the last user message.

    Images are only added to the outgoing request payload; the stored chat message is untouched.
    """
    if not sources or not user or not model_supports_vision(model):
        return form_data

    from open_webui.models.config import Config

    config = await Config.get_many(
        'rag.page_images.enabled',
        'rag.page_images.pages',
        'rag.page_images.max_per_query',
        'rag.page_images.max_width',
        'rag.page_images.quality',
    )
    if not config.get('rag.page_images.enabled', True):
        return form_data

    pages_mode = config.get('rag.page_images.pages') or 'scanned'
    if pages_mode not in ('scanned', 'all'):
        pages_mode = 'scanned'
    max_pages = max(1, int(config.get('rag.page_images.max_per_query') or 3))
    max_width = max(256, int(config.get('rag.page_images.max_width') or 1280))
    quality = min(95, max(1, int(config.get('rag.page_images.quality') or 78)))

    candidates = collect_page_candidates(sources, pages_mode)
    target = next(
        (message for message in reversed(form_data.get('messages', [])) if message.get('role') == 'user'), None
    )
    if not candidates or target is None:
        return form_data

    file_cache = {}
    added = 0
    for file_id, page, source_name in candidates:
        if added >= max_pages:
            break
        file = await _get_readable_pdf_file(file_id, file_cache, user)
        if file is None:
            continue
        try:
            data_url = await _load_page_data_url(file, page, max_width, quality)
        except Exception as e:
            log.warning('Failed to load page image %s page %s: %s', file_id, page + 1, e)
            continue

        _append_page_parts(
            target,
            [
                {
                    'type': 'text',
                    'text': f'\n\nRetrieved page image from "{source_name}", page {page + 1}:\n',
                },
                {'type': 'image_url', 'image_url': {'url': data_url}},
            ],
        )
        added += 1

    return form_data
