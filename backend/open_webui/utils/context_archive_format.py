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
ARCHIVE_FOOTER_MARKER = '[archive '
_WHITESPACE_RE = re.compile(r'\s+')
ARCHIVE_STUB_RE = re.compile(r'\[archived\s+[^\]]*\bref="([^"]+)"[^\]]*\]')
ARCHIVE_FOOTER_RE = re.compile(r'\[archive\s+[^\]]*\bref="([^"]+)"[^\]]*\]')
_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


def estimate_archive_tokens(text: str | None) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


def count_archive_lines(text: str | None) -> int:
    if not text:
        return 0
    return text.count('\n') + (0 if text.endswith('\n') else 1)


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
    """Short deterministic reference derived from the scoped entry hash."""
    del chat_id
    return f'arc:{entry_id[:12]}'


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
    """Render a compact stub with a stable ref, kind, size, line count, and short summary."""
    content = item.get('content') or ''
    chars = item.get('chars') if item.get('chars') is not None else len(content)
    lines = item.get('line_count')
    if lines is None and content:
        lines = count_archive_lines(content)
    attrs: list[tuple[str, Any]] = [
        ('ref', item.get('ref') or ''),
        ('kind', item.get('kind') or 'other'),
        ('chars', chars),
    ]
    if lines is not None:
        attrs.append(('lines', lines))
    attrs.append(
        (
            'approx_tokens',
            item.get('estimated_tokens') or item.get('tokens') or estimate_archive_tokens(content),
        )
    )
    if item.get('tool_name'):
        attrs.append(('tool', item['tool_name']))
    summary = item.get('summary') or summarize_archive_text(content or item.get('preview') or '', max_chars=120)
    if summary:
        attrs.append(('summary', summary))
    encoded = ' '.join(f'{key}="{html.escape(str(value), quote=True)}"' for key, value in attrs if value != '')
    return f'[{ARCHIVE_STUB_MARKER[1:]}{encoded}]'


def make_tool_archive_footer(item: dict[str, Any]) -> str:
    """Render a minimal footer tag attached to non-truncated archived tool outputs."""
    content = item.get('content') or ''
    chars = item.get('chars') if item.get('chars') is not None else len(content)
    lines = item.get('line_count')
    if lines is None:
        lines = count_archive_lines(content)
    attrs = [
        ('ref', item.get('ref') or ''),
        ('chars', chars),
        ('lines', lines),
    ]
    encoded = ' '.join(f'{key}="{html.escape(str(value), quote=True)}"' for key, value in attrs if value != '')
    return f'[{ARCHIVE_FOOTER_MARKER[1:]}{encoded}]'


def extract_archive_stub(text: Any) -> str | None:
    if not isinstance(text, str):
        return None
    match = ARCHIVE_STUB_RE.search(text)
    return match.group(0) if match else None


def extract_archive_footer_attrs(text: Any) -> dict[str, str] | None:
    if not isinstance(text, str):
        return None
    matches = list(ARCHIVE_FOOTER_RE.finditer(text))
    if not matches:
        return None
    return {key: html.unescape(value) for key, value in _ATTR_RE.findall(matches[-1].group(0))}


def strip_archive_footer(text: str) -> str:
    return ARCHIVE_FOOTER_RE.sub('', text).strip()


def is_archive_stub(text: Any) -> bool:
    return isinstance(text, str) and text.strip().startswith(ARCHIVE_STUB_MARKER)
