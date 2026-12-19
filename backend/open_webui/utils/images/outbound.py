"""Downscale and convert images sent to model providers.

The stored chat and uploaded files keep their original images. Only the
outbound request payload is rewritten, so a slow connection does not have to
carry full-resolution renders on every model call.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import logging
import threading
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

log = logging.getLogger(__name__)

CONFIG_ENABLED_KEY = 'model_images.optimize.enabled'
CONFIG_MAX_SIDE_KEY = 'model_images.optimize.max_side'
CONFIG_FORMAT_KEY = 'model_images.optimize.format'
CONFIG_QUALITY_KEY = 'model_images.optimize.quality'

CONFIG_KEYS = (
    CONFIG_ENABLED_KEY,
    CONFIG_MAX_SIDE_KEY,
    CONFIG_FORMAT_KEY,
    CONFIG_QUALITY_KEY,
)

DEFAULT_MAX_SIDE = 1568
DEFAULT_FORMAT = 'jpeg'
DEFAULT_QUALITY = 85
MIN_MAX_SIDE = 256
MAX_MAX_SIDE = 4096
MIN_QUALITY = 40
MAX_QUALITY = 95
FORMATS = ('jpeg', 'webp', 'png')

# A single huge image could exhaust memory while decoding. Keep the transformed
# cache bounded by bytes as well as by count.
MAX_INPUT_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 100_000_000
CACHE_MAX_BYTES = 64 * 1024 * 1024
TRANSFORM_CONCURRENCY = 4

_IMAGE_MIME_TYPES = {
    'jpeg': 'image/jpeg',
    'webp': 'image/webp',
    'png': 'image/png',
}


@dataclass(frozen=True)
class ImageOptimizationSettings:
    max_side: int = DEFAULT_MAX_SIDE
    format: str = DEFAULT_FORMAT
    quality: int = DEFAULT_QUALITY


@dataclass(frozen=True)
class OptimizedImage:
    media_type: str
    data: str


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def normalize_settings(values: dict[str, Any]) -> ImageOptimizationSettings:
    image_format = str(values.get(CONFIG_FORMAT_KEY) or DEFAULT_FORMAT).strip().lower()
    if image_format not in FORMATS:
        image_format = DEFAULT_FORMAT
    return ImageOptimizationSettings(
        max_side=_clamp(values.get(CONFIG_MAX_SIDE_KEY), DEFAULT_MAX_SIDE, MIN_MAX_SIDE, MAX_MAX_SIDE),
        format=image_format,
        quality=_clamp(values.get(CONFIG_QUALITY_KEY), DEFAULT_QUALITY, MIN_QUALITY, MAX_QUALITY),
    )


async def get_image_optimization_settings() -> ImageOptimizationSettings | None:
    from open_webui.models.config import Config

    values = await Config.get_many(*CONFIG_KEYS)
    if not values.get(CONFIG_ENABLED_KEY):
        return None
    return normalize_settings(values)


class _BoundedCache:
    def __init__(self, max_bytes: int = CACHE_MAX_BYTES):
        self._entries: OrderedDict[str, OptimizedImage | None] = OrderedDict()
        self._bytes = 0
        self._max_bytes = max_bytes
        self._lock = threading.Lock()

    @staticmethod
    def _entry_size(key: str, value: OptimizedImage | None) -> int:
        size = len(key) + 120
        if value is not None:
            size += len(value.media_type) + len(value.data)
        return size

    def get(self, key: str) -> tuple[bool, OptimizedImage | None]:
        with self._lock:
            if key not in self._entries:
                return False, None
            value = self._entries.pop(key)
            self._entries[key] = value
            return True, value

    def set(self, key: str, value: OptimizedImage | None) -> None:
        size = self._entry_size(key, value)
        if size > self._max_bytes:
            return
        with self._lock:
            if key in self._entries:
                old = self._entries.pop(key)
                self._bytes -= self._entry_size(key, old)
            while self._entries and self._bytes + size > self._max_bytes:
                old_key, old = self._entries.popitem(last=False)
                self._bytes -= self._entry_size(old_key, old)
            self._entries[key] = value
            self._bytes += size

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0


_cache = _BoundedCache()


def clear_image_optimization_cache() -> None:
    _cache.clear()


def _parse_image_data_uri(value: Any) -> tuple[str, str] | None:
    if not isinstance(value, str) or value[:5].lower() != 'data:':
        return None
    header, separator, payload = value[5:].partition(',')
    if not separator or not payload:
        return None
    params = header.split(';')
    media_type = params[0].strip().lower()
    if not media_type.startswith('image/') or 'base64' not in {param.strip().lower() for param in params[1:]}:
        return None
    return media_type, payload


def _has_transparency(image: Image.Image) -> bool:
    return image.mode in ('RGBA', 'LA', 'PA', 'La', 'RGBa') or 'transparency' in image.info


def _flatten_for_jpeg(image: Image.Image) -> Image.Image:
    if _has_transparency(image):
        rgba = image.convert('RGBA')
        background = Image.new('RGB', rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel('A'))
        return background
    if image.mode != 'RGB':
        return image.convert('RGB')
    return image


def _prepare_for_webp(image: Image.Image) -> Image.Image:
    if _has_transparency(image):
        return image.convert('RGBA')
    if image.mode != 'RGB':
        return image.convert('RGB')
    return image


def _transform_image_bytes(raw: bytes, settings: ImageOptimizationSettings) -> tuple[str, bytes] | None:
    if not raw or len(raw) > MAX_INPUT_BYTES:
        return None

    try:
        with Image.open(io.BytesIO(raw)) as source:
            if getattr(source, 'is_animated', False):
                return None
            if source.width * source.height > MAX_IMAGE_PIXELS:
                return None
            source.load()
            image = ImageOps.exif_transpose(source)

            resized = False
            width, height = image.size
            longest = max(width, height)
            if longest > settings.max_side:
                scale = settings.max_side / longest
                image = image.resize(
                    (max(1, round(width * scale)), max(1, round(height * scale))),
                    Image.Resampling.LANCZOS,
                )
                resized = True

            if settings.format == 'png':
                if not resized:
                    return None
                buffer = io.BytesIO()
                image.save(buffer, format='PNG', optimize=True)
                encoded = buffer.getvalue()
                media_type = _IMAGE_MIME_TYPES['png']
            elif settings.format == 'webp':
                image = _prepare_for_webp(image)
                buffer = io.BytesIO()
                image.save(buffer, format='WEBP', quality=settings.quality, method=4)
                encoded = buffer.getvalue()
                media_type = _IMAGE_MIME_TYPES['webp']
            else:
                image = _flatten_for_jpeg(image)
                buffer = io.BytesIO()
                image.save(
                    buffer,
                    format='JPEG',
                    quality=settings.quality,
                    optimize=True,
                    progressive=True,
                )
                encoded = buffer.getvalue()
                media_type = _IMAGE_MIME_TYPES['jpeg']
    except (OSError, SyntaxError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return None

    if not resized and len(encoded) >= len(raw):
        return None
    return media_type, encoded


def _optimize_image(media_type: str, data: str, settings: ImageOptimizationSettings) -> OptimizedImage | None:
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError, TypeError):
        return None

    transformed = _transform_image_bytes(raw, settings)
    if transformed is None:
        return None
    output_media_type, output_bytes = transformed
    return OptimizedImage(output_media_type, base64.b64encode(output_bytes).decode('ascii'))


def _cache_key(media_type: str, data: str, settings: ImageOptimizationSettings) -> str:
    digest = hashlib.sha256()
    digest.update(f'{settings.format}:{settings.max_side}:{settings.quality}\0'.encode())
    digest.update(media_type.encode('utf-8', 'ignore'))
    digest.update(b'\0')
    digest.update(data.encode('utf-8', 'ignore'))
    return digest.hexdigest()


def _optimize_and_cache(
    key: str, media_type: str, data: str, settings: ImageOptimizationSettings
) -> OptimizedImage | None:
    found, cached = _cache.get(key)
    if found:
        return cached
    try:
        result = _optimize_image(media_type, data, settings)
    except Exception:
        log.debug('Could not optimize outgoing image', exc_info=True)
        result = None
    _cache.set(key, result)
    return result


async def _optimize_pairs(
    pairs: Iterable[tuple[str, str]], settings: ImageOptimizationSettings
) -> dict[tuple[str, str], OptimizedImage | None]:
    unique = list(dict.fromkeys(pairs))
    results: dict[tuple[str, str], OptimizedImage | None] = {}
    pending = []
    for media_type, data in unique:
        key = _cache_key(media_type, data, settings)
        found, cached = _cache.get(key)
        if found:
            results[(media_type, data)] = cached
        else:
            pending.append((key, media_type, data))

    if pending:
        semaphore = asyncio.Semaphore(TRANSFORM_CONCURRENCY)

        async def process(key: str, media_type: str, data: str) -> None:
            try:
                async with semaphore:
                    result = await asyncio.to_thread(_optimize_and_cache, key, media_type, data, settings)
            except Exception:
                log.debug('Could not optimize outgoing image', exc_info=True)
                result = None
            results[(media_type, data)] = result

        await asyncio.gather(*(process(*item) for item in pending))
    return results


async def _optimize_data_url_map(urls: Iterable[str], settings: ImageOptimizationSettings) -> dict[str, str]:
    parsed_by_url: dict[str, tuple[str, str]] = {}
    for url in dict.fromkeys(urls):
        parsed = _parse_image_data_uri(url)
        if parsed is not None:
            parsed_by_url[url] = parsed
    if not parsed_by_url:
        return {}

    results = await _optimize_pairs(parsed_by_url.values(), settings)
    optimized_urls = {}
    for url, key in parsed_by_url.items():
        result = results.get(key)
        if result is not None:
            optimized_urls[url] = f'data:{result.media_type};base64,{result.data}'
    return optimized_urls


def _collect_image_urls(value: Any, urls: list[str]) -> None:
    if isinstance(value, list):
        for item in value:
            _collect_image_urls(item, urls)
        return
    if not isinstance(value, dict):
        return

    if value.get('type') in ('image_url', 'input_image'):
        image_data = value.get('image_url')
        if isinstance(image_data, str):
            urls.append(image_data)
        elif isinstance(image_data, dict) and isinstance(image_data.get('url'), str):
            urls.append(image_data['url'])

    for key in ('content', 'output'):
        nested = value.get(key)
        if isinstance(nested, list):
            _collect_image_urls(nested, urls)


def _replace_image_urls(value: Any, url_map: dict[str, str]) -> tuple[Any, bool]:
    if isinstance(value, list):
        changed = False
        new_items = []
        for item in value:
            new_item, item_changed = _replace_image_urls(item, url_map)
            changed |= item_changed
            new_items.append(new_item)
        return (new_items if changed else value), changed
    if not isinstance(value, dict):
        return value, False

    updates = {}
    if value.get('type') in ('image_url', 'input_image'):
        image_data = value.get('image_url')
        if isinstance(image_data, str):
            new_url = url_map.get(image_data)
            if new_url is not None and new_url != image_data:
                updates['image_url'] = new_url
        elif isinstance(image_data, dict):
            url = image_data.get('url')
            new_url = url_map.get(url) if isinstance(url, str) else None
            if new_url is not None and new_url != url:
                updates['image_url'] = {**image_data, 'url': new_url}

    for key in ('content', 'output'):
        nested = value.get(key)
        if isinstance(nested, list):
            new_nested, nested_changed = _replace_image_urls(nested, url_map)
            if nested_changed:
                updates[key] = new_nested

    if updates:
        return {**value, **updates}, True
    return value, False


async def optimize_chat_payload_images(form_data: dict) -> dict:
    """Return a copy of the chat payload with inline images optimized in place of originals."""
    if not isinstance(form_data, dict):
        return form_data
    messages = form_data.get('messages')
    if not isinstance(messages, list) or not messages:
        return form_data

    settings = await get_image_optimization_settings()
    if settings is None:
        return form_data

    urls: list[str] = []
    _collect_image_urls(messages, urls)
    if not urls:
        return form_data

    url_map = await _optimize_data_url_map(urls, settings)
    if not url_map:
        return form_data

    new_messages, changed = _replace_image_urls(messages, url_map)
    if not changed:
        return form_data
    log.debug('Optimized %d outgoing image(s)', sum(1 for url in dict.fromkeys(urls) if url in url_map))
    return {**form_data, 'messages': new_messages}


async def optimize_image_data_urls(images: list[str]) -> list[str]:
    """Optimize a list of data URLs, keeping non-data-URL entries as they are."""
    if not isinstance(images, list) or not images:
        return images
    settings = await get_image_optimization_settings()
    if settings is None:
        return images

    url_map = await _optimize_data_url_map(images, settings)
    if not url_map:
        return images
    return [url_map.get(image, image) for image in images]


def _collect_anthropic_pairs(blocks: Any, pairs: list[tuple[str, str]]) -> None:
    if not isinstance(blocks, list):
        return
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get('type') == 'image':
            source = block.get('source')
            if (
                isinstance(source, dict)
                and source.get('type') == 'base64'
                and isinstance(source.get('data'), str)
                and source['data']
            ):
                pairs.append((source.get('media_type') or 'image/png', source['data']))
        nested = block.get('content')
        if isinstance(nested, list):
            _collect_anthropic_pairs(nested, pairs)


def _replace_anthropic_images(blocks: list, results: dict[tuple[str, str], OptimizedImage | None]) -> tuple[list, bool]:
    changed = False
    new_blocks = []
    for block in blocks:
        if not isinstance(block, dict):
            new_blocks.append(block)
            continue

        updates = {}
        if block.get('type') == 'image':
            source = block.get('source')
            if isinstance(source, dict) and source.get('type') == 'base64' and isinstance(source.get('data'), str):
                key = (source.get('media_type') or 'image/png', source['data'])
                result = results.get(key)
                if result is not None:
                    updates['source'] = {
                        **source,
                        'media_type': result.media_type,
                        'data': result.data,
                    }

        nested = block.get('content')
        if isinstance(nested, list):
            new_nested, nested_changed = _replace_anthropic_images(nested, results)
            if nested_changed:
                updates['content'] = new_nested

        if updates:
            new_blocks.append({**block, **updates})
            changed = True
        else:
            new_blocks.append(block)
    return (new_blocks if changed else blocks), changed


async def optimize_anthropic_payload_images(payload: dict) -> dict:
    """Optimize inline base64 image blocks in a native Anthropic Messages payload."""
    if not isinstance(payload, dict):
        return payload
    messages = payload.get('messages')
    if not isinstance(messages, list) or not messages:
        return payload

    settings = await get_image_optimization_settings()
    if settings is None:
        return payload

    pairs: list[tuple[str, str]] = []
    for message in messages:
        if isinstance(message, dict) and isinstance(message.get('content'), list):
            _collect_anthropic_pairs(message['content'], pairs)
    if not pairs:
        return payload

    results = await _optimize_pairs(pairs, settings)
    if not any(results.get(pair) is not None for pair in dict.fromkeys(pairs)):
        return payload

    changed = False
    new_messages = []
    for message in messages:
        if isinstance(message, dict) and isinstance(message.get('content'), list):
            new_content, content_changed = _replace_anthropic_images(message['content'], results)
            if content_changed:
                new_messages.append({**message, 'content': new_content})
                changed = True
            else:
                new_messages.append(message)
        else:
            new_messages.append(message)

    if not changed:
        return payload
    log.debug('Optimized images in outgoing Anthropic payload')
    return {**payload, 'messages': new_messages}
