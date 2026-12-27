"""Stable archive references and compact model-visible stubs."""

from __future__ import annotations

import hashlib
import html
import re
from typing import Any

ARCHIVE_KINDS = (
    'user_message',
    'attachment',
    'assistant_reply',
    'tool_call',
    'tool_result',
    'reasoning',
)

ARCHIVE_STUB_MARKER = '[archived '
_WHITESPACE_RE = re.compile(r'\s+')


def estimate_archive_tokens(text: str | None) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


def archive_entry_id(
    chat_id: str,
    kind: str,
    source_key: str,
    content: str,
    *,
    user_id: str | None = None,
) -> str:
    """Deterministic id scoped to the owning user so repeated projections reuse the same entry."""
    digest = hashlib.sha256(
        f'{user_id or ""}\0{chat_id}\0{kind}\0{source_key or ""}\0{content or ""}'.encode('utf-8', 'replace')
    ).hexdigest()
    return digest[:24]


def archive_ref(chat_id: str, entry_id: str) -> str:
    return f'ctx:{chat_id}:arc:{entry_id}'


def summarize_archive_text(text: str | None, max_chars: int = 160) -> str:
    if not text:
        return ''
    summary = _WHITESPACE_RE.sub(' ', text).strip()
    if len(summary) > max_chars:
        summary = f'{summary[: max_chars - 1].rstrip()}…'
    return summary


def archive_preview(text: str | None, max_chars: int = 500) -> str:
    if not text:
        return ''
    if len(text) <= max_chars:
        return text
    return text[:max_chars]


def make_archive_stub(item: dict[str, Any]) -> str:
    """Render a compact stub with a stable ref, kind, size, and short summary."""
    attrs = [
        ('ref', item.get('ref') or ''),
        ('kind', item.get('kind') or 'other'),
        ('chars', item.get('chars') or len(item.get('content') or '')),
        (
            'approx_tokens',
            item.get('estimated_tokens') or item.get('tokens') or estimate_archive_tokens(item.get('content') or ''),
        ),
    ]
    if item.get('tool_name'):
        attrs.append(('tool', item['tool_name']))
    summary = item.get('summary') or summarize_archive_text(
        item.get('content') or item.get('preview') or '', max_chars=120
    )
    if summary:
        attrs.append(('summary', summary))
    encoded = ' '.join(f'{key}="{html.escape(str(value), quote=True)}"' for key, value in attrs if value != '')
    return f'[{ARCHIVE_STUB_MARKER[1:]}{encoded}]'


def is_archive_stub(text: Any) -> bool:
    return isinstance(text, str) and text.strip().startswith(ARCHIVE_STUB_MARKER)
