"""Stable context identities for model requests.

`ctx_id` identifies the logical conversation context rather than a single model
request. It stays unchanged through compaction, subagent conversations, and
forks so provider-side session affinity and request tracing remain predictable.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from open_webui.models.chats import Chats
from open_webui.utils.chat_id import is_saved_chat_id

log = logging.getLogger(__name__)


def new_ctx_id() -> str:
    """Return a fresh opaque context identifier."""
    return str(uuid4())


def _clean_ctx_id(value: Any) -> str | None:
    if isinstance(value, str):
        value = value.strip()
        if value:
            return value
    return None


async def resolve_chat_ctx_id(chat_id: str | None) -> str | None:
    """Resolve the immutable `ctx_id` for a chat id without requiring a request."""
    normalized = _clean_ctx_id(chat_id)
    if not normalized:
        return None
    if not is_saved_chat_id(normalized):
        # Temporary chats and channels use their stable chat id directly.
        return normalized
    return await _resolve_saved_chat_ctx_id(normalized, set())


async def _resolve_saved_chat_ctx_id(chat_id: str, visited: set[str]) -> str:
    if chat_id in visited:
        # Malformed parent cycles fall back to the current chat id.
        return chat_id
    visited.add(chat_id)

    row = await Chats.get_chat_metadata_by_id(chat_id)
    if row is None:
        # A new chat is not inserted yet, and a deleted chat keeps its old identity.
        return chat_id

    meta = row.meta if isinstance(row.meta, dict) else {}
    stored = _clean_ctx_id(meta.get('ctx_id'))
    if stored:
        return stored

    # Subagent chats and timer chats carry parent_chat_id; forks carry forked_from.
    parent_id = _clean_ctx_id(meta.get('parent_chat_id')) or _clean_ctx_id(meta.get('forked_from'))
    if parent_id:
        inherited = await _resolve_saved_chat_ctx_id(parent_id, visited)
        if inherited:
            await Chats.set_chat_ctx_id(chat_id, inherited)
            return inherited

    # Top-level chats use their own id; persisting it locks the identity for descendants.
    await Chats.set_chat_ctx_id(chat_id, chat_id)
    return chat_id


async def ensure_ctx_id(request=None, metadata: dict | None = None) -> str:
    """Ensure `metadata['ctx_id']` and the request state carry a non-empty context id.

    Precedence:
    1. Explicit metadata ctx_id (already injected by the chat or caller).
    2. Stable ctx_id resolved from explicit metadata/request-state chat_id.
    3. Request-state metadata ctx_id.
    4. Request-scoped ctx_id created for this HTTP request.
    5. A newly generated id.
    """
    metadata = metadata if isinstance(metadata, dict) else {}
    request_state = getattr(request, 'state', None) if request is not None else None
    request_metadata = getattr(request_state, 'metadata', None) if request_state is not None else None
    if not isinstance(request_metadata, dict):
        request_metadata = None

    ctx_id = _clean_ctx_id(metadata.get('ctx_id'))
    if not ctx_id:
        chat_id = _clean_ctx_id(metadata.get('chat_id')) or _clean_ctx_id((request_metadata or {}).get('chat_id'))
        if chat_id:
            ctx_id = await resolve_chat_ctx_id(chat_id)
    if not ctx_id:
        ctx_id = _clean_ctx_id((request_metadata or {}).get('ctx_id'))

    if not ctx_id:
        ctx_id = _clean_ctx_id(getattr(request_state, 'ctx_id', None)) if request_state is not None else None

    if not ctx_id:
        ctx_id = new_ctx_id()

    if request is not None:
        try:
            request.state.ctx_id = ctx_id
        except Exception:
            log.debug('Unable to store ctx_id on request state', exc_info=True)
        if request_metadata is not None and not _clean_ctx_id(request_metadata.get('ctx_id')):
            request_metadata['ctx_id'] = ctx_id

    metadata['ctx_id'] = ctx_id
    return ctx_id


def fallback_ctx_id(metadata: dict | None = None, request=None) -> str:
    """Synchronously resolve a non-empty ctx_id for header templates and detached calls."""
    metadata = metadata if isinstance(metadata, dict) else None
    request_state = getattr(request, 'state', None) if request is not None else None

    ctx_id = _clean_ctx_id((metadata or {}).get('ctx_id')) or _clean_ctx_id((metadata or {}).get('chat_id'))
    if not ctx_id:
        ctx_id = _clean_ctx_id(getattr(request_state, 'ctx_id', None))
    if not ctx_id:
        ctx_id = new_ctx_id()
        if request_state is not None:
            try:
                request.state.ctx_id = ctx_id
            except Exception:
                pass

    if metadata is not None:
        metadata['ctx_id'] = ctx_id
    return ctx_id
