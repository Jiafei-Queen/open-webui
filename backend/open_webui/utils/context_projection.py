"""Projected, budget-aware view of a model request.

The stored chat remains untouched. This module builds the model-visible context,
classifies its token usage, protects user content, and mechanically elides old
agentic workflow when the request crosses its effective context threshold.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException
from open_webui.utils.context_archive_format import (
    archive_entry_id,
    archive_ref,
    count_archive_lines,
    estimate_archive_tokens,
    extract_archive_footer_attrs,
    extract_archive_stub,
    is_archive_stub,
    make_archive_stub,
    strip_archive_footer,
    summarize_archive_text,
)
from open_webui.utils.json_codec import JSONCodec

MEDIA_TOKEN_ESTIMATE = 1000
DEFAULT_OUTPUT_TOKEN_RESERVE = 4096
SUMMARY_MARKER = '[CONVERSATION SUMMARY]\n'
ASSISTANT_OMITTED_PLACEHOLDER = '[Earlier assistant reply omitted from active context]'
USER_OMITTED_PLACEHOLDER = '[Earlier user message omitted from active context]'
SYNTHETIC_MESSAGE_KEY = '_open_webui_synthetic'
SOURCE_MESSAGE_ID_KEY = '_open_webui_source_message_id'
SOURCE_ITEM_ID_KEY = '_open_webui_source_item_id'
SOURCE_INDEX_KEY = '_open_webui_source_index'

MEDIA_PART_TYPES = {
    'image',
    'image_url',
    'input_image',
    'input_audio',
    'audio',
    'video_url',
    'video',
    'input_video',
}
REASONING_KEYS = (
    'reasoning',
    'reasoning_content',
    'thinking',
    'reasoning_details',
    'reasoning_items',
)
CATEGORY_KEYS = (
    'system',
    'tools',
    'summary',
    'user_messages',
    'attachments',
    'images',
    'assistant_replies',
    'reasoning',
    'tool_calls',
    'tool_results',
    'other',
)
CONVERSATION_CATEGORY_KEYS = CATEGORY_KEYS[3:]

BASE64_DATA_URI_RE = re.compile(r'data:[\w/+.;=%-]*;base64,[A-Za-z0-9+/=]*')
ATTACHED_FILES_RE = re.compile(r'<attached_files>.*?</attached_files>', re.S)
FILE_TAG_RE = re.compile(r'<file\b[^>]*/>')


class ContextBudgetExceededError(HTTPException):
    """Raised before provider dispatch when protected context cannot fit the threshold."""

    def __init__(self, detail: dict):
        super().__init__(status_code=400, detail=detail)
        self.budget = detail


@dataclass
class ProjectionResult:
    messages: list[dict]
    breakdown: dict
    threshold: int
    before_tokens: int
    after_tokens: int
    changed: bool = False
    protected_tokens: int = 0
    fixed_tokens: int = 0
    omitted_messages: int = 0
    omitted_categories: dict[str, int] = field(default_factory=dict)
    archive_items: list[dict] = field(default_factory=list)


def _empty_categories() -> dict[str, int]:
    return dict.fromkeys(CATEGORY_KEYS, 0)


def is_synthetic_message(message: dict) -> bool:
    return bool(message.get(SYNTHETIC_MESSAGE_KEY))


def is_real_user_message(message: dict) -> bool:
    return message.get('role') == 'user' and not is_synthetic_message(message)


def _content_plain_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                text = part.get('text')
                if isinstance(text, str):
                    parts.append(text)
                elif isinstance(part.get('content'), str):
                    parts.append(part['content'])
        return '\n'.join(parts)
    return ''


def _model_system_is_present(messages: list[dict], model_system: str | None) -> bool:
    if not model_system or not model_system.strip():
        return True
    needle = ' '.join(model_system.split())
    for message in messages:
        if message.get('role') != 'system':
            continue
        haystack = ' '.join(_content_plain_text(message.get('content')).split())
        if needle and needle in haystack:
            return True
    return False


def _text_tokens(text: Any) -> int:
    if not isinstance(text, str):
        text = '' if text is None else str(text)
    return max(1, len(text) // 4) if text else 0


def _json_tokens(value: Any) -> int:
    if value is None:
        return 0
    if not isinstance(value, str):
        try:
            value = JSONCodec.dumps(value, ensure_ascii=False)
        except Exception:
            value = str(value)
    return _text_tokens(value)


def _strip_encrypted(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _strip_encrypted(item) for key, item in value.items() if key not in ('encrypted_content', 'id')}
    if isinstance(value, list):
        return [_strip_encrypted(item) for item in value]
    return value


def _media_label(part: dict) -> str:
    media = part.get('image_url') or part.get('input_audio') or part.get('video_url') or part.get('audio')
    if isinstance(media, dict):
        url = media.get('url') or media.get('data')
    else:
        url = media
    if isinstance(url, str) and url:
        return url[:80] if not url.startswith('data:') else f'{part.get("type", "media")} (inline)'
    return str(part.get('type') or 'media')


def _extract_inline_media(text: str, categories: dict, attachments: list | None = None) -> str:
    def replace(match: re.Match) -> str:
        categories['images'] += MEDIA_TOKEN_ESTIMATE
        if attachments is not None:
            attachments.append({'name': 'inline image', 'kind': 'image', 'tokens': MEDIA_TOKEN_ESTIMATE})
        return '[inline image]'

    return BASE64_DATA_URI_RE.sub(replace, text)


def _add_text_tokens(text: str, categories: dict, default_key: str, attachments: list | None = None) -> None:
    if not text:
        return
    remaining = _extract_inline_media(text, categories, attachments)
    for match in ATTACHED_FILES_RE.finditer(remaining):
        block = match.group(0)
        categories['attachments'] += _text_tokens(block)
        if attachments is not None:
            for tag in FILE_TAG_RE.findall(block):
                name_match = re.search(r'\b(?:name|id|url)="([^"]*)"', tag)
                attachments.append(
                    {
                        'name': (name_match.group(1) if name_match else 'attached file')[:160],
                        'kind': 'file',
                        'tokens': max(1, _text_tokens(tag)),
                    }
                )
        remaining = remaining.replace(block, '')
    remaining = remaining.strip()
    if remaining:
        # Inline data URIs replaced by _extract_inline_media count as media tokens above.
        categories[default_key] += _text_tokens(remaining)


def _add_system_text(text: str, categories: dict) -> None:
    if not text:
        return
    summary_index = text.find(SUMMARY_MARKER)
    if summary_index == -1:
        categories['system'] += _text_tokens(text)
        return
    prefix = text[:summary_index].strip()
    if prefix:
        categories['system'] += _text_tokens(prefix)
    categories['summary'] += _text_tokens(text[summary_index:])


def _add_content_categories(
    content: Any,
    categories: dict,
    default_key: str,
    attachments: list | None = None,
    *,
    is_system: bool = False,
) -> None:
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                categories[default_key] += _text_tokens(part)
                continue
            if part.get('type') in MEDIA_PART_TYPES:
                categories['images'] += MEDIA_TOKEN_ESTIMATE
                if attachments is not None:
                    attachments.append({'name': _media_label(part), 'kind': 'image', 'tokens': MEDIA_TOKEN_ESTIMATE})
                continue
            text = part.get('text')
            if not isinstance(text, str):
                text = part.get('content') if isinstance(part.get('content'), str) else None
            if text is not None:
                if is_system:
                    _add_system_text(text, categories)
                else:
                    _add_text_tokens(text, categories, default_key, attachments)
            else:
                categories[default_key] += _json_tokens(part)
        return
    if isinstance(content, str):
        if is_system:
            _add_system_text(content, categories)
        else:
            _add_text_tokens(content, categories, default_key, attachments)
        return
    if content is not None:
        categories[default_key] += _json_tokens(content)


def _message_breakdown(message: dict) -> tuple[dict, list[dict]]:
    categories = _empty_categories()
    attachments: list[dict] = []
    role = message.get('role')
    if is_synthetic_message(message):
        # Runtime-injected context (tool images, retrieved context) is not user-authored.
        categories['other'] += 4
        _add_content_categories(message.get('content'), categories, 'other', attachments)
        files = message.get('files')
        if files:
            compact = BASE64_DATA_URI_RE.sub('', JSONCodec.dumps(files, ensure_ascii=False))
            categories['attachments'] += _text_tokens(compact)
        return categories, attachments
    if role == 'system':
        categories['system'] += 4
        _add_content_categories(message.get('content'), categories, 'system', attachments, is_system=True)
    elif role == 'user':
        categories['user_messages'] += 4
        _add_content_categories(message.get('content'), categories, 'user_messages', attachments)
        files = message.get('files')
        if files:
            compact = BASE64_DATA_URI_RE.sub('', JSONCodec.dumps(files, ensure_ascii=False))
            categories['attachments'] += _text_tokens(compact)
            if isinstance(files, list):
                for file in files:
                    if isinstance(file, dict):
                        attachments.append(
                            {
                                'name': str(file.get('name') or file.get('id') or file.get('url') or 'file')[:160],
                                'kind': str(file.get('type') or 'file'),
                                'tokens': max(1, _text_tokens(JSONCodec.dumps(file, ensure_ascii=False)))
                                if file.get('context') != 'full'
                                else max(1, _text_tokens(str(file.get('name') or file.get('id') or 'file'))),
                            }
                        )
    elif role == 'assistant':
        categories['assistant_replies'] += 4
        _add_content_categories(message.get('content'), categories, 'assistant_replies', attachments)
        for key in REASONING_KEYS:
            value = message.get(key)
            if value:
                categories['reasoning'] += (
                    _json_tokens(_strip_encrypted(value)) if not isinstance(value, str) else _text_tokens(value)
                )
        tool_calls = message.get('tool_calls') or message.get('function_call')
        if tool_calls:
            categories['tool_calls'] += _json_tokens(tool_calls)
    elif role in ('tool', 'function'):
        categories['tool_results'] += 4
        _add_content_categories(message.get('content'), categories, 'tool_results', attachments)
        files = message.get('files')
        if files:
            compact = BASE64_DATA_URI_RE.sub('', JSONCodec.dumps(files, ensure_ascii=False))
            categories['attachments'] += _text_tokens(compact)
    else:
        categories['other'] += 4
        _add_content_categories(message.get('content'), categories, 'other', attachments)
    return categories, attachments


def analyze_messages(messages: list[dict], model_system: str | None = None) -> tuple[dict, list[dict]]:
    """Return per-category token estimates and attachment metadata for processed messages."""
    categories = _empty_categories()
    attachments: list[dict] = []
    for index, message in enumerate(messages):
        message_categories, message_attachments = _message_breakdown(message)
        for key, value in message_categories.items():
            categories[key] += value
        for attachment in message_attachments:
            attachments.append({**attachment, 'message_index': index})
    if model_system and not _model_system_is_present(messages, model_system):
        categories['system'] += _text_tokens(model_system)
    return categories, attachments


def estimate_request_breakdown(messages: list[dict], tools: Any = None, model_system: str | None = None) -> dict:
    """Estimate a full request breakdown, keeping legacy ``conversation`` totals."""
    categories, _ = analyze_messages(messages, model_system)
    categories['tools'] = _json_tokens(tools) if tools else 0
    conversation = sum(categories[key] for key in CONVERSATION_CATEGORY_KEYS)
    total = sum(categories.values())
    return {
        **categories,
        'conversation': conversation,
        'total': total,
        'estimated_tokens': total,
    }


def _model_context_window(model: dict | None, params: dict | None = None) -> int | None:
    candidates = []
    params = params or {}
    for source in (params, model or {}):
        if not isinstance(source, dict):
            continue
        for key in ('context_window', 'context_length', 'max_context_length', 'model_context_window'):
            value = source.get(key)
            if isinstance(value, (int, float, str)):
                candidates.append(value)
        if source is params:
            candidates.append(source.get('num_ctx'))
        else:
            info = source.get('info') if isinstance(source.get('info'), dict) else {}
            info_params = info.get('params') if isinstance(info.get('params'), dict) else {}
            openai_meta = source.get('openai') if isinstance(source.get('openai'), dict) else {}
            info_openai = info.get('openai') if isinstance(info.get('openai'), dict) else {}
            candidates.extend(
                [
                    info.get('context_window'),
                    info.get('context_length'),
                    info_params.get('num_ctx'),
                    info_params.get('context_window'),
                    openai_meta.get('context_length'),
                    info_openai.get('context_length'),
                ]
            )
    for candidate in candidates:
        try:
            value = int(candidate)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return None


def _explicit_output_reserve(params: dict | None) -> int | None:
    params = params or {}
    for key in ('max_tokens', 'max_completion_tokens', 'num_predict', 'max_output_tokens'):
        value = params.get(key)
        try:
            tokens = int(value)
        except (TypeError, ValueError):
            continue
        if tokens > 0:
            return tokens
    return None


def resolve_context_window(model: dict | None, params: dict | None = None) -> int | None:
    return _model_context_window(model, params)


def resolve_output_reserve(model: dict | None, params: dict | None = None, window: int | None = None) -> int:
    explicit = _explicit_output_reserve(params)
    reserve = explicit or DEFAULT_OUTPUT_TOKEN_RESERVE
    if window:
        reserve = min(reserve, max(1, window // 2))
    return reserve


def resolve_effective_threshold(
    configured_threshold: int,
    token_cap: int,
    metadata: dict | None = None,
    model: dict | None = None,
) -> int:
    """Threshold capped by the global cap and by the model window minus output reserve."""
    metadata = metadata or {}
    params = metadata.get('params') if isinstance(metadata.get('params'), dict) else {}
    configured = params.get('compact_token_threshold')
    try:
        configured = int(configured) if configured is not None else 0
    except (TypeError, ValueError):
        configured = 0
    threshold = min(configured if configured > 0 else configured_threshold, token_cap)
    window = resolve_context_window(model or metadata.get('model'), params)
    if window:
        reserve = resolve_output_reserve(model or metadata.get('model'), params, window)
        threshold = min(threshold, max(1, window - reserve))
    return max(1, threshold)


def resolve_user_keep_turns(global_value: int, metadata: dict | None = None) -> int:
    metadata = metadata or {}
    params = metadata.get('params') if isinstance(metadata.get('params'), dict) else {}
    override = params.get('compact_user_keep_turns')
    try:
        value = int(override) if override is not None else int(global_value)
    except (TypeError, ValueError):
        value = int(global_value)
    return max(0, value)


def _protected_user_indices(messages: list[dict], user_keep_turns: int) -> set[int]:
    user_indices = [index for index, message in enumerate(messages) if is_real_user_message(message)]
    if user_keep_turns > 0:
        return set(user_indices[-user_keep_turns:])
    return set(user_indices)


def _build_budget_detail(
    *,
    breakdown: dict,
    threshold: int,
    fixed_tokens: int,
    protected_tokens: int,
    protected_categories: dict,
    attachments: list[dict],
    protected_messages: list[dict],
    protected_indices: set[int],
    user_keep_turns: int,
    context_window: int | None,
    output_reserve: int | None,
) -> dict:
    used = fixed_tokens + protected_tokens
    excess = max(0, used - threshold)
    largest = sorted(
        (
            {
                'name': item.get('name', 'attachment'),
                'kind': item.get('kind', 'file'),
                'tokens': item.get('tokens', 0),
                'message_index': item.get('message_index'),
            }
            for item in attachments
            if item.get('message_index') in protected_indices
        ),
        key=lambda item: item['tokens'],
        reverse=True,
    )[:5]
    fixed_parts = {
        'system': breakdown.get('system', 0),
        'tools': breakdown.get('tools', 0),
        'summary': breakdown.get('summary', 0),
    }
    protected_parts = {
        'user_messages': protected_categories.get('user_messages', 0),
        'attachments': protected_categories.get('attachments', 0),
        'images': protected_categories.get('images', 0),
        'other': sum(
            protected_categories.get(key, 0)
            for key in CONVERSATION_CATEGORY_KEYS
            if key not in {'user_messages', 'attachments', 'images'}
        ),
        'total': protected_tokens,
    }
    message = (
        f'Context budget exceeded before calling the model: protected user content and fixed request '
        f'overhead need {used:,} tokens, exceeding the compaction threshold of {threshold:,} tokens by '
        f'{excess:,} tokens. Fixed overhead: {fixed_tokens:,} tokens '
        f'(system {fixed_parts["system"]:,}, tools {fixed_parts["tools"]:,}, summary {fixed_parts["summary"]:,}); '
        f'protected user messages and attachments: {protected_tokens:,} tokens '
        f'(messages {protected_parts["user_messages"]:,}, attachments {protected_parts["attachments"]:,}, '
        f'images {protected_parts["images"]:,}). '
        'Remove or reduce the largest attachments/messages, reduce the system prompt/tool definitions, '
        'or lower user_keep_turns if omitting older user content is acceptable.'
    )
    return {
        'code': 'context_budget_exceeded',
        'message': message,
        'threshold': threshold,
        'used': used,
        'excess': excess,
        'fixed': fixed_parts,
        'protected_user': protected_parts,
        'largest_attachments': largest,
        'largest_protected_messages': protected_messages[:5],
        'user_keep_turns': user_keep_turns,
        **({'context_window': context_window} if context_window else {}),
        **({'output_reserve': output_reserve} if output_reserve else {}),
    }


def _has_visible_content(message: dict) -> bool:
    content = message.get('content')
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return bool(content)
    return content is not None


def _tool_groups(messages: list[dict]) -> list[tuple[int, int]]:
    groups = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if message.get('role') == 'assistant' and (message.get('tool_calls') or message.get('function_call')):
            end = index + 1
            while end < len(messages) and messages[end].get('role') in ('tool', 'function'):
                end += 1
            groups.append((index, end))
            index = end
            continue
        index += 1
    return groups


def _recent_keep_message_ids(messages: list[dict]) -> set[int]:
    keep: set[int] = set()
    user_indices = [index for index, message in enumerate(messages) if is_real_user_message(message)]
    last_user = user_indices[-1] if user_indices else -1
    groups = _tool_groups(messages)
    current_groups = [group for group in groups if group[0] > last_user]
    if current_groups:
        start, end = current_groups[-1]
        # Keep synthetic follow-ups (for example tool-result images) attached to the active round.
        while end < len(messages) and is_synthetic_message(messages[end]):
            end += 1
        keep.update(id(messages[index]) for index in range(start, end))
    if messages and messages[-1].get('role') in ('assistant', 'tool', 'function'):
        keep.add(id(messages[-1]))
    return keep


def _working_total(messages: list[dict], tools: Any, model_system: str | None) -> int:
    return estimate_request_breakdown(messages, tools, model_system)['total']


def _copy_without_keys(message: dict, keys: tuple[str, ...]) -> dict:
    return {key: value for key, value in message.items() if key not in keys}


def _source_message_id(message: dict) -> str | None:
    value = message.get(SOURCE_MESSAGE_ID_KEY) or message.get('id')
    return str(value) if value else None


def _content_for_archive(content: Any) -> str:
    if isinstance(content, str):
        return content
    text = _content_plain_text(content)
    if text:
        return text
    if content is None:
        return ''
    try:
        encoded = JSONCodec.dumps(content, ensure_ascii=False)
    except Exception:
        encoded = str(content)
    return BASE64_DATA_URI_RE.sub('[inline media]', encoded)


def _reasoning_text(message: dict) -> str:
    parts = []
    for key in REASONING_KEYS:
        value = message.get(key)
        if not value:
            continue
        if isinstance(value, str):
            parts.append(value)
        else:
            try:
                parts.append(JSONCodec.dumps(_strip_encrypted(value), ensure_ascii=False))
            except Exception:
                parts.append(str(value))
    return '\n'.join(part for part in parts if part)


def _append_stub_to_content(message: dict, stubs: list[str]) -> dict:
    stubs = [stub for stub in stubs if stub]
    if not stubs:
        return message
    content = message.get('content')
    if isinstance(content, list):
        content = [*content, *[{'type': 'text', 'text': stub} for stub in stubs]]
    else:
        existing = content if isinstance(content, str) else ''
        parts = [existing.strip(), *stubs] if existing and existing.strip() else stubs
        content = '\n'.join(parts)
    return {**message, 'content': content}


def _elide_old_reasoning(messages: list[dict], keep_ids: set[int], archive_item) -> tuple[list[dict], bool]:
    changed = False
    result = []
    for message in messages:
        if (
            message.get('role') == 'assistant'
            and id(message) not in keep_ids
            and not message.get('tool_calls')
            and not message.get('function_call')
            and any(message.get(key) for key in REASONING_KEYS)
        ):
            reasoning = _reasoning_text(message)
            entry = archive_item(
                'reasoning',
                reasoning,
                message,
                source_suffix='reasoning',
                title='Assistant reasoning',
                summary=summarize_archive_text(reasoning, max_chars=120),
            )
            message = _copy_without_keys(message, REASONING_KEYS)
            if entry and _has_visible_content(message):
                message = _append_stub_to_content(message, [make_archive_stub(entry)])
            changed = True
        result.append(message)
    return result, changed


def _format_tool_call(call: dict) -> str:
    if not isinstance(call, dict):
        return str(call)
    function = call.get('function') if isinstance(call.get('function'), dict) else call
    name = function.get('name') or call.get('name') or 'tool'
    arguments = function.get('arguments') if function.get('arguments') is not None else call.get('arguments', '')
    if not isinstance(arguments, str):
        try:
            arguments = JSONCodec.dumps(arguments, ensure_ascii=False)
        except Exception:
            arguments = str(arguments)
    call_id = call.get('id') or call.get('call_id') or ''
    return f'{name}({arguments})' + (f' [{call_id}]' if call_id else '')


def _call_name_map(calls: list) -> dict[str, str]:
    names: dict[str, str] = {}
    for call in calls:
        if not isinstance(call, dict):
            continue
        function = call.get('function') if isinstance(call.get('function'), dict) else call
        name = function.get('name') or call.get('name')
        call_id = call.get('id') or call.get('call_id')
        if call_id and name:
            names[str(call_id)] = str(name)
    return names


def _reuse_archived_tool_stub(text: str, tool_name: str | None) -> str | None:
    existing_stub = extract_archive_stub(text)
    if existing_stub:
        return existing_stub
    footer = extract_archive_footer_attrs(text)
    if not footer or not footer.get('ref'):
        return None
    clean_text = strip_archive_footer(text)
    try:
        chars = int(footer.get('chars') or 0) or len(clean_text)
    except (TypeError, ValueError):
        chars = len(clean_text)
    try:
        lines = int(footer.get('lines') or 0) or None
    except (TypeError, ValueError):
        lines = None
    return make_archive_stub(
        {
            'ref': footer['ref'],
            'kind': 'tool_result',
            'chars': chars,
            'line_count': lines,
            'estimated_tokens': estimate_archive_tokens(clean_text) if clean_text else max(1, chars // 4),
            'tool_name': tool_name,
            'summary': summarize_archive_text(clean_text, max_chars=120),
        }
    )


def _elide_old_tool_groups(messages: list[dict], keep_ids: set[int], archive_item) -> tuple[list[dict], bool]:
    changed = False
    result = []
    index = 0
    while index < len(messages):
        message = messages[index]
        role = message.get('role')
        if role == 'assistant' and (message.get('tool_calls') or message.get('function_call')):
            if id(message) in keep_ids:
                result.append(message)
                index += 1
                continue
            end = index + 1
            while end < len(messages) and messages[end].get('role') in ('tool', 'function'):
                end += 1
            group = messages[index:end]
            calls = message.get('tool_calls') or []
            if message.get('function_call') and not calls:
                calls = [message['function_call']]
            call_names_by_id = _call_name_map(calls)
            call_names = [
                str((call.get('function') if isinstance(call.get('function'), dict) else call).get('name') or '')
                for call in calls
                if isinstance(call, dict)
            ]
            tool_names = ','.join(dict.fromkeys(name for name in call_names if name))
            first_call = calls[0] if calls and isinstance(calls[0], dict) else {}
            first_call_id = first_call.get('id') or first_call.get('call_id') or None

            reasoning = _reasoning_text(message)
            reasoning_entry = None
            if reasoning:
                reasoning_entry = archive_item(
                    'reasoning',
                    reasoning,
                    message,
                    source_suffix='reasoning',
                    title='Assistant reasoning',
                    summary=summarize_archive_text(reasoning, max_chars=120),
                )

            reused_stubs: list[str] = []
            unarchived_blocks: list[str] = []
            for tool_message in group[1:]:
                call_id = str(tool_message.get('tool_call_id') or tool_message.get('name') or '')
                text = _content_for_archive(tool_message.get('content'))
                if not text:
                    continue
                reused = _reuse_archived_tool_stub(text, call_names_by_id.get(call_id) or tool_names or None)
                if reused:
                    reused_stubs.append(reused)
                else:
                    unarchived_blocks.append(f'[{call_id}]\n{text}' if call_id else text)

            entry = None
            if unarchived_blocks or not reused_stubs:
                archive_lines = []
                if calls:
                    archive_lines.append('Tool calls:')
                    archive_lines.extend(_format_tool_call(call) for call in calls)
                if unarchived_blocks:
                    archive_lines.append('Tool results:')
                    archive_lines.extend(unarchived_blocks)
                group_content = '\n'.join(archive_lines)
                if group_content:
                    entry = archive_item(
                        'tool_result' if unarchived_blocks else 'tool_call',
                        group_content,
                        message,
                        source_suffix=':'.join(
                            str(call.get('id') or call.get('call_id') or '') for call in calls if isinstance(call, dict)
                        )
                        or 'tool_round',
                        tool_name=tool_names or None,
                        call_id=first_call_id,
                        title='Archived tool round',
                        summary=summarize_archive_text(group_content, max_chars=120),
                    )
            stubs = [make_archive_stub(item) for item in (reasoning_entry, entry) if item] + reused_stubs
            stripped = _copy_without_keys(message, ('tool_calls', 'function_call', *REASONING_KEYS))
            if stubs:
                stripped = _append_stub_to_content(
                    {**stripped, 'content': _content_plain_text(stripped.get('content'))}, stubs
                )
            if _has_visible_content(stripped):
                result.append(stripped)
            changed = True
            index = end
            continue
        if role in ('tool', 'function'):
            if id(message) not in keep_ids:
                changed = True
                index += 1
                continue
        result.append(message)
        index += 1
    return result, changed


def _stub_old_assistant_replies(messages: list[dict], keep_ids: set[int], archive_item) -> tuple[list[dict], bool]:
    changed = False
    result = []
    for message in messages:
        if (
            message.get('role') == 'assistant'
            and id(message) not in keep_ids
            and _has_visible_content(message)
            and not is_archive_stub(message.get('content'))
        ):
            content = message.get('content')
            archive_content = _content_for_archive(content)
            entry = archive_item(
                'assistant_reply',
                archive_content,
                message,
                source_suffix='reply',
                title='Assistant reply',
                summary=summarize_archive_text(archive_content, max_chars=120),
            )
            message = {
                **_copy_without_keys(message, REASONING_KEYS),
                'content': make_archive_stub(entry) if entry else ASSISTANT_OMITTED_PLACEHOLDER,
            }
            message.pop('tool_calls', None)
            message.pop('function_call', None)
            message.pop('files', None)
            changed = True
        result.append(message)
    return result, changed


def _drop_old_non_user_messages(messages: list[dict], keep_ids: set[int]) -> tuple[list[dict], bool]:
    result = []
    changed = False
    for message in messages:
        if message.get('role') == 'system' or is_real_user_message(message) or id(message) in keep_ids:
            result.append(message)
            continue
        changed = True
    return result, changed


def _attachment_archive_text(message: dict) -> str:
    files = []
    for file in message.get('files') or []:
        if not isinstance(file, dict):
            continue
        cleaned = {}
        for key, value in file.items():
            if isinstance(value, str) and value.startswith('data:'):
                cleaned[key] = '[inline media omitted]'
            else:
                cleaned[key] = value
        files.append(cleaned)
    media_parts = []
    content = message.get('content')
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get('type') in MEDIA_PART_TYPES:
                media_parts.append({'type': part.get('type'), 'label': _media_label(part)})
    if not files and not media_parts:
        return ''
    payload = {}
    if files:
        payload['files'] = files
    if media_parts:
        payload['media'] = media_parts
    return JSONCodec.dumps(payload, ensure_ascii=False)


def _stub_unprotected_user_messages(
    messages: list[dict], protected_ids: set[int], archive_item
) -> tuple[list[dict], bool]:
    changed = False
    result = []
    for message in messages:
        if is_real_user_message(message) and id(message) not in protected_ids:
            plain_content = _content_for_archive(message.get('content'))
            entry = archive_item(
                'user_message',
                plain_content,
                message,
                source_suffix='message',
                title='User message',
                summary=summarize_archive_text(plain_content, max_chars=120),
            )
            attachment_text = _attachment_archive_text(message)
            attachment_entry = None
            if attachment_text:
                attachment_entry = archive_item(
                    'attachment',
                    attachment_text,
                    message,
                    source_suffix='attachments',
                    title='User attachments',
                    summary=summarize_archive_text(attachment_text, max_chars=120),
                )
            if entry or attachment_entry:
                stubs = [make_archive_stub(item) for item in (entry, attachment_entry) if item]
                content = '\n'.join(stubs)
            else:
                content = USER_OMITTED_PLACEHOLDER
            message = {
                key: value for key, value in message.items() if key not in ('files', 'tool_calls', 'function_call')
            }
            message['content'] = content
            changed = True
        result.append(message)
    return result, changed


def _build_active_overflow_detail(
    *,
    breakdown: dict,
    threshold: int,
    fixed_tokens: int,
    protected_tokens: int,
    context_window: int | None,
    output_reserve: int | None,
) -> dict:
    used = breakdown['total']
    excess = max(0, used - threshold)
    message = (
        f'Context budget exceeded after compacting older history: the remaining active context '
        f'(including protected user content and the current tool round) needs {used:,} tokens, '
        f'exceeding the compaction threshold of {threshold:,} tokens by {excess:,} tokens. '
        'Reduce the current tool output/attachments or increase the threshold/model context window.'
    )
    return {
        'code': 'context_budget_exceeded',
        'reason': 'active_context_exceeds_threshold',
        'message': message,
        'threshold': threshold,
        'used': used,
        'excess': excess,
        'fixed_tokens': fixed_tokens,
        'protected_user_tokens': protected_tokens,
        'active_context': {key: breakdown.get(key, 0) for key in CONVERSATION_CATEGORY_KEYS},
        **({'context_window': context_window} if context_window else {}),
        **({'output_reserve': output_reserve} if output_reserve else {}),
    }


def project_request(
    messages: list[dict],
    *,
    threshold: int,
    user_keep_turns: int = 0,
    tools: Any = None,
    model_system: str | None = None,
    context_window: int | None = None,
    output_reserve: int | None = None,
    archive_chat_id: str | None = None,
    archive_user_id: str | None = None,
) -> ProjectionResult:
    """Analyze and mechanically compact a processed model request in place-copy."""

    breakdown = estimate_request_breakdown(messages, tools, model_system)
    per_message = [_message_breakdown(message) for message in messages]
    protected_indices = _protected_user_indices(messages, user_keep_turns)
    protected_categories = _empty_categories()
    for index in protected_indices:
        for key, value in per_message[index][0].items():
            protected_categories[key] += value
    attachments = [
        {**attachment, 'message_index': index} for index in range(len(messages)) for attachment in per_message[index][1]
    ]
    fixed_tokens = breakdown['system'] + breakdown['tools'] + breakdown['summary']
    protected_tokens = sum(protected_categories[key] for key in CONVERSATION_CATEGORY_KEYS)
    if fixed_tokens + protected_tokens > threshold:
        protected_messages = sorted(
            (
                {
                    'message_index': index,
                    'tokens': sum(per_message[index][0][key] for key in CONVERSATION_CATEGORY_KEYS),
                    'preview': _content_plain_text(messages[index].get('content'))[:120]
                    or str(messages[index].get('role'))[:120],
                }
                for index in protected_indices
            ),
            key=lambda item: item['tokens'],
            reverse=True,
        )
        raise ContextBudgetExceededError(
            _build_budget_detail(
                breakdown=breakdown,
                threshold=threshold,
                fixed_tokens=fixed_tokens,
                protected_tokens=protected_tokens,
                protected_categories=protected_categories,
                attachments=attachments,
                protected_messages=protected_messages,
                protected_indices=protected_indices,
                user_keep_turns=user_keep_turns,
                context_window=context_window,
                output_reserve=output_reserve,
            )
        )

    before_tokens = breakdown['total']
    if before_tokens <= threshold:
        return ProjectionResult(
            messages=messages,
            breakdown=breakdown,
            threshold=threshold,
            before_tokens=before_tokens,
            after_tokens=before_tokens,
            protected_tokens=protected_tokens,
            fixed_tokens=fixed_tokens,
        )

    working = [dict(message) for message in messages]
    protected_ids = {id(working[index]) for index in protected_indices}
    keep_ids = _recent_keep_message_ids(working)
    archive_items: list[dict] = []
    archived_refs: set[str] = set()

    def archive_item(
        kind: str,
        content: Any,
        message: dict,
        *,
        source_suffix: str = '',
        tool_name: str | None = None,
        call_id: str | None = None,
        item_id: str | None = None,
        title: str | None = None,
        summary: str | None = None,
    ) -> dict | None:
        if not archive_chat_id or not content:
            return None
        text = content if isinstance(content, str) else str(content)
        if not text:
            return None
        message_id = _source_message_id(message)
        source_key = f'{message_id or ""}:{source_suffix or call_id or item_id or kind}'
        entry_id = archive_entry_id(archive_chat_id, kind, source_key, text, user_id=archive_user_id)
        ref = archive_ref(archive_chat_id, entry_id)
        for existing in archive_items:
            if existing['ref'] == ref:
                return existing
        item = {
            'id': entry_id,
            'ref': ref,
            'kind': kind,
            'content': text,
            'source_key': source_key,
            'message_id': message_id,
            'item_id': item_id or message.get(SOURCE_ITEM_ID_KEY),
            'call_id': call_id,
            'tool_name': tool_name,
            'title': title,
            'summary': summary or summarize_archive_text(text, max_chars=120),
            'chars': len(text),
            'line_count': count_archive_lines(text),
            'estimated_tokens': estimate_archive_tokens(text),
        }
        if ref not in archived_refs:
            archived_refs.add(ref)
            archive_items.append(item)
        return item

    phases = (
        lambda msgs: _elide_old_reasoning(msgs, keep_ids, archive_item),
        lambda msgs: _elide_old_tool_groups(msgs, keep_ids, archive_item),
        lambda msgs: _stub_old_assistant_replies(msgs, keep_ids, archive_item),
    )
    for phase in phases:
        working, changed = phase(working)
        if changed and _working_total(working, tools, model_system) <= threshold:
            break

    if _working_total(working, tools, model_system) > threshold:
        working, _ = _drop_old_non_user_messages(working, keep_ids)
    if _working_total(working, tools, model_system) > threshold and user_keep_turns > 0:
        working, _ = _stub_unprotected_user_messages(working, protected_ids, archive_item)

    final_breakdown = estimate_request_breakdown(working, tools, model_system)
    if final_breakdown['total'] > threshold:
        raise ContextBudgetExceededError(
            _build_active_overflow_detail(
                breakdown=final_breakdown,
                threshold=threshold,
                fixed_tokens=fixed_tokens,
                protected_tokens=protected_tokens,
                context_window=context_window,
                output_reserve=output_reserve,
            )
        )
    return ProjectionResult(
        messages=working,
        breakdown=final_breakdown,
        threshold=threshold,
        before_tokens=before_tokens,
        after_tokens=final_breakdown['total'],
        changed=working != messages,
        protected_tokens=protected_tokens,
        fixed_tokens=fixed_tokens,
        omitted_messages=max(0, len(messages) - len(working)),
        omitted_categories={
            key: max(0, breakdown.get(key, 0) - final_breakdown.get(key, 0))
            for key in CATEGORY_KEYS
            if breakdown.get(key, 0) > final_breakdown.get(key, 0)
        },
        archive_items=archive_items,
    )
