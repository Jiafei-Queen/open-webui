"""Vision-model summaries for scanned PDF pages used as retrieval text."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging

from open_webui.config import DEFAULT_PAGE_IMAGE_SUMMARY_PROMPT, PAGE_IMAGE_SUMMARY_TIMEOUT
from open_webui.constants import TASKS
from open_webui.models.config import Config
from open_webui.retrieval.loaders.base import Document
from open_webui.retrieval.page_images import (
    get_cached_page_summary,
    get_or_render_page_image,
    model_supports_vision,
    save_cached_page_summary,
)
from open_webui.utils.chat import generate_chat_completion
from open_webui.utils.models import add_tether_model
from open_webui.utils.payload import apply_params_to_form_data

log = logging.getLogger(__name__)


class PageSummaryUnavailableError(RuntimeError):
    pass


async def resolve_page_summary_model(request, user) -> tuple[str, dict, dict]:
    models = await add_tether_model(request, user, None)
    config = await Config.get_many(
        'system_model.page_image.model',
        'system_model.default',
        'system_model.external',
        'system_model.params',
    )
    params = config.get('system_model.params') or {}
    if not isinstance(params, dict):
        params = {}

    task_model = (config.get('system_model.page_image.model') or '').strip()
    fallback_model = (config.get('system_model.default') or '').strip()
    external_model = (config.get('system_model.external') or '').strip()

    for candidate in (task_model, fallback_model, external_model):
        if not candidate or candidate.startswith('agent:') or candidate not in models:
            continue
        if model_supports_vision(models[candidate]):
            return candidate, models[candidate], params
        if candidate == task_model:
            raise PageSummaryUnavailableError(f'Page image summary model "{candidate}" does not support vision.')

    if task_model and not task_model.startswith('agent:') and task_model not in models:
        raise PageSummaryUnavailableError(f'Page image summary model "{task_model}" is not available.')
    if fallback_model and not fallback_model.startswith('agent:') and fallback_model not in models:
        raise PageSummaryUnavailableError(f'System model "{fallback_model}" is not available.')
    raise PageSummaryUnavailableError(
        'No vision model is configured for page image summaries. '
        'Choose a Page Image Summary Model or System Model in Admin Settings.'
    )


def _response_text(response) -> str:
    if not isinstance(response, dict):
        detail = getattr(response, 'body', None)
        raise RuntimeError(f'Unexpected page summary response: {detail or type(response).__name__}')
    choices = response.get('choices') or []
    if not choices:
        detail = response.get('detail') or response.get('error')
        raise RuntimeError(f'Page summary model returned no choices: {detail or "empty response"}')
    message = choices[0].get('message') or {}
    content = message.get('content')
    if isinstance(content, list):
        content = '\n'.join(
            str(part.get('text') or '') for part in content if isinstance(part, dict) and part.get('text') is not None
        )
    if not isinstance(content, str):
        raise RuntimeError('Page summary model returned no text content.')
    return content


async def summarize_page_image(
    request,
    user,
    file_id: str,
    file_path: str,
    page: int,
    *,
    file_hash: str,
    model_id: str,
    model: dict,
    params: dict,
    prompt: str,
    max_width: int,
    quality: int,
) -> str:
    prompt = prompt or DEFAULT_PAGE_IMAGE_SUMMARY_PROMPT
    cache_key = '|'.join(
        (
            file_hash or file_id,
            str(page),
            model_id,
            hashlib.sha256(prompt.encode()).hexdigest(),
            str(max_width),
            str(quality),
        )
    )
    cached = get_cached_page_summary(file_id, cache_key)
    if cached is not None:
        return cached

    image_bytes = await asyncio.to_thread(
        get_or_render_page_image,
        file_id,
        file_path,
        page,
        max_width,
        quality,
    )
    data_url = f'data:image/jpeg;base64,{base64.b64encode(image_bytes).decode("ascii")}'
    payload = {
        'model': model_id,
        'messages': [
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': prompt},
                    {'type': 'image_url', 'image_url': {'url': data_url}},
                ],
            }
        ],
        'stream': False,
        'metadata': {'task': str(TASKS.PAGE_IMAGE_SUMMARY)},
    }
    generation_params = dict(params)
    generation_params.setdefault('max_tokens', 1200)
    payload = apply_params_to_form_data(payload, model, generation_params)
    from open_webui.utils.context_compaction import apply_task_context_projection

    await apply_task_context_projection(payload, payload.get('metadata') or {}, model)
    response = await asyncio.wait_for(
        generate_chat_completion(request, form_data=payload, user=user, bypass_filter=True),
        timeout=PAGE_IMAGE_SUMMARY_TIMEOUT,
    )
    summary = _response_text(response).strip()
    save_cached_page_summary(file_id, cache_key, summary)
    return summary


def _page_image_settings(config: dict) -> tuple[str, int, int, int, str]:
    pages_mode = config.get('rag.page_images.pages') or 'scanned'
    if pages_mode not in ('scanned', 'all'):
        pages_mode = 'scanned'
    min_text_chars = max(0, int(config.get('rag.page_images.min_text_chars') or 0))
    max_width = max(256, int(config.get('rag.page_images.max_width') or 1280))
    quality = min(95, max(1, int(config.get('rag.page_images.quality') or 78)))
    prompt = config.get('rag.page_images.summary_prompt') or DEFAULT_PAGE_IMAGE_SUMMARY_PROMPT
    return pages_mode, min_text_chars, max_width, quality, prompt


def _get_page_docs(docs: list[Document]) -> list[tuple[int, Document]]:
    page_docs = []
    for doc in docs:
        page = doc.metadata.get('page')
        if isinstance(page, float) and page.is_integer():
            page = int(page)
        if isinstance(page, int) and not isinstance(page, bool) and page >= 0:
            page_docs.append((page, doc))
    return page_docs


async def _summarize_scanned_pages(
    request,
    user,
    file,
    file_path: str,
    scanned_pages: list[tuple[int, Document]],
    model_config: tuple[str, dict, dict],
    settings: tuple[int, int, str],
) -> None:
    model_id, model, params = model_config
    max_width, quality, prompt = settings
    file_hash = (file.meta or {}).get('file_hash') or file.hash or file.id
    for page, doc in scanned_pages:
        try:
            summary = await summarize_page_image(
                request,
                user,
                file.id,
                file_path,
                page,
                file_hash=file_hash,
                model_id=model_id,
                model=model,
                params=params,
                prompt=prompt,
                max_width=max_width,
                quality=quality,
            )
        except Exception as e:
            log.warning('Unable to summarize scanned page %s of file %s: %s', page + 1, file.id, e)
            if not (doc.page_content or '').strip():
                raise PageSummaryUnavailableError(
                    f'Failed to summarize scanned page {page + 1} of "{file.filename}": {e}'
                ) from e
            continue
        doc.page_content = summary
        doc.metadata = {**doc.metadata, 'page_image': True}


async def enrich_pdf_page_images(
    request,
    user,
    file,
    file_path: str,
    docs: list[Document],
    config: dict,
) -> list[Document]:
    """Replace scanned-page text with vision summaries and mark pages eligible for query images."""
    pages_mode, min_text_chars, max_width, quality, prompt = _page_image_settings(config)
    page_docs = _get_page_docs(docs)
    if not page_docs:
        return docs

    scanned_pages = [(page, doc) for page, doc in page_docs if len((doc.page_content or '').strip()) < min_text_chars]
    scanned_page_set = {page for page, _ in scanned_pages}

    for page, doc in page_docs:
        if pages_mode == 'all' or page in scanned_page_set:
            doc.metadata = {**doc.metadata, 'page_image': True}

    if not scanned_pages:
        return docs

    try:
        model_config = await resolve_page_summary_model(request, user)
    except Exception as e:
        raise PageSummaryUnavailableError(str(e)) from e

    await _summarize_scanned_pages(
        request,
        user,
        file,
        file_path,
        scanned_pages,
        model_config,
        (max_width, quality, prompt),
    )
    return docs
