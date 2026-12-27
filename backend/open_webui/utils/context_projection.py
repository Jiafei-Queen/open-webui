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
from open_webui.utils.json_codec import JSONCodec

MEDIA_TOKEN_ESTIMATE = 1000
DEFAULT_OUTPUT_TOKEN_RESERVE = 4096
SUMMARY_MARKER = '[CONVERSATION SUMMARY]\n'
ASSISTANT_OMITTED_PLACEHOLDER = '[Earlier assistant reply omitted from active context]'
USER_OMITTED_PLACEHOLDER = '[Earlier user message omitted from active context]'
SYNTHETIC_MESSAGE_KEY = '_open_webui_synthetic'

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


def _elide_old_reasoning(messages: list[dict], keep_ids: set[int]) -> tuple[list[dict], bool]:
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
            message = _copy_without_keys(message, REASONING_KEYS)
            changed = True
        result.append(message)
    return result, changed


def _elide_old_tool_groups(messages: list[dict], keep_ids: set[int]) -> tuple[list[dict], bool]:
    kept_call_ids = {
        call.get('id')
        for message in messages
        if message.get('role') == 'assistant' and id(message) in keep_ids
        for call in message.get('tool_calls') or []
        if call.get('id')
    }
    changed = False
    result = []
    for message in messages:
        role = message.get('role')
        if role == 'assistant' and (message.get('tool_calls') or message.get('function_call')):
            if id(message) in keep_ids:
                result.append(message)
                continue
            stripped = _copy_without_keys(message, ('tool_calls', 'function_call', *REASONING_KEYS))
            changed = True
            if _has_visible_content(stripped):
                result.append(stripped)
            continue
        if role in ('tool', 'function') and id(message) not in keep_ids:
            call_id = message.get('tool_call_id')
            if call_id and call_id in kept_call_ids:
                result.append(message)
                continue
            changed = True
            continue
        result.append(message)
    return result, changed


def _stub_old_assistant_replies(messages: list[dict], keep_ids: set[int]) -> tuple[list[dict], bool]:
    changed = False
    result = []
    for message in messages:
        if message.get('role') == 'assistant' and id(message) not in keep_ids and _has_visible_content(message):
            message = {
                **_copy_without_keys(message, REASONING_KEYS),
                'content': ASSISTANT_OMITTED_PLACEHOLDER,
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


def _stub_unprotected_user_messages(messages: list[dict], protected_ids: set[int]) -> tuple[list[dict], bool]:
    changed = False
    result = []
    for message in messages:
        if is_real_user_message(message) and id(message) not in protected_ids:
            message = {
                key: value for key, value in message.items() if key not in ('files', 'tool_calls', 'function_call')
            }
            message['content'] = USER_OMITTED_PLACEHOLDER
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

    phases = (
        lambda msgs: _elide_old_reasoning(msgs, keep_ids),
        lambda msgs: _elide_old_tool_groups(msgs, keep_ids),
        lambda msgs: _stub_old_assistant_replies(msgs, keep_ids),
    )
    for phase in phases:
        working, changed = phase(working)
        if changed and _working_total(working, tools, model_system) <= threshold:
            break

    if _working_total(working, tools, model_system) > threshold:
        working, _ = _drop_old_non_user_messages(working, keep_ids)
    if _working_total(working, tools, model_system) > threshold and user_keep_turns > 0:
        working, _ = _stub_unprotected_user_messages(working, protected_ids)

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
    )
