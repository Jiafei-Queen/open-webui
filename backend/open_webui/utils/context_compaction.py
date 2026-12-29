from __future__ import annotations

import logging
from typing import Any

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from open_webui.models.chat_context_archive import ChatContextArchives
from open_webui.models.chats import Chats
from open_webui.models.config import Config
from open_webui.utils.chat_id import is_saved_chat_id
from open_webui.utils.context_archive import (
    ARCHIVE_EXEMPT_TOOLS,
    TOOL_OUTPUT_ARCHIVE_MIN_CHARS,
    get_archive_stats,
    persist_archive_items,
)
from open_webui.utils.context_archive_format import (
    ARCHIVE_FOOTER_RE,
    ARCHIVE_STUB_RE,
    count_archive_lines,
    extract_archive_footer_attrs,
    extract_archive_stub,
    make_tool_archive_footer,
    strip_archive_footer,
    summarize_archive_text,
)
from open_webui.utils.context_projection import (
    CATEGORY_KEYS,
    SOURCE_MESSAGE_ID_KEY,
    ContextBudgetExceededError,
    ProjectionResult,
    estimate_request_breakdown,
    project_request,
    resolve_context_window,
    resolve_effective_threshold,
    resolve_output_reserve,
    resolve_user_keep_turns,
)
from open_webui.utils.ctx_id import resolve_chat_ctx_id
from open_webui.utils.json_codec import JSONCodec
from open_webui.utils.misc import (
    convert_output_to_messages,
    get_content_from_message,
    get_last_user_message,
    get_message_list,
    is_empty_reply,
)
from open_webui.utils.payload import apply_params_to_form_data
from open_webui.utils.task import (
    prompt_template,
    prompt_variables_template,
    replace_messages_variable,
    replace_prompt_variable,
)

log = logging.getLogger(__name__)

DEFAULT_CONTEXT_COMPACTION_PROMPT = """### Task:
Summarize the conversation history being compacted out of the active chat context into a concise work ledger so the assistant can continue reliably.

### Instructions:
- Preserve the user's current objective, explicit requirements, constraints, and preferences.
- Preserve decisions already made, completed work, active work, blockers, next steps, and relevant files, commands, or results.
- Preserve exact identifiers, paths, commands, error strings, URLs, and important values.
- Preserve archive references (e.g. `arc:...`) for high-value tool outputs or reference materials that the assistant may need to inspect verbatim later via `read_chat_archive`; list only important materials with a concise one-line description under `## Archived References`, omitting trivial tool calls.
- Do not rewrite or drop user requirements; only summarize the history that is leaving the active context.
- Be factual and specific. Do not invent details.
- Use these headings exactly:
  ## Objective
  ## Requirements
  ## Decisions
  ## Work State
  ## Next Move
  ## Relevant Files
  ## Archived References
  ## Important Context

### Previous Summary:
{{PREVIOUS_SUMMARY}}

### Archived References Available:
{{ARCHIVED_REFERENCES}}

### Messages Being Compacted:
{{COMPACTED_MESSAGES}}

### Recent Messages Kept In Context:
{{RECENT_MESSAGES}}"""

SUMMARY_REQUIRED_HEADINGS = (
    '## Objective',
    '## Requirements',
    '## Decisions',
    '## Work State',
    '## Next Move',
    '## Relevant Files',
    '## Archived References',
    '## Important Context',
)


async def apply_context_projection(
    form_data: dict,
    metadata: dict,
    model: dict | None = None,
    *,
    model_system: str | None = None,
) -> ProjectionResult:
    """Compute the final projected request view and enforce the protected context budget."""
    config = await _load_config()
    threshold = resolve_effective_threshold(
        config['token_threshold'], config['token_cap'], metadata, model or metadata.get('model')
    )
    params = metadata.get('params') if isinstance(metadata.get('params'), dict) else {}
    model_ref = model or metadata.get('model')
    context_window = resolve_context_window(model_ref, params)
    output_reserve = resolve_output_reserve(model_ref, params, context_window) if context_window else None
    if model_system is None:
        model_system = _model_system_prompt(model_ref)
    messages = form_data.get('messages') or []
    tools = form_data.get('tools')
    internal_task = bool(metadata.get('task'))
    chat_id = metadata.get('chat_id') if isinstance(metadata.get('chat_id'), str) else None
    user_id = metadata.get('user_id') if isinstance(metadata.get('user_id'), str) else None
    if config['enable']:
        result = project_request(
            messages,
            threshold=threshold,
            user_keep_turns=resolve_user_keep_turns(config.get('user_keep_turns', 0), metadata),
            tools=tools,
            model_system=model_system,
            context_window=context_window,
            output_reserve=output_reserve,
            archive_chat_id=None if internal_task else chat_id,
            archive_user_id=None if internal_task else user_id,
        )
        form_data['messages'] = result.messages
        if result.archive_items and chat_id and user_id and not internal_task:
            await persist_archive_items(chat_id, user_id, result.archive_items)
    else:
        breakdown = estimate_request_breakdown(messages, tools, model_system)
        result = ProjectionResult(
            messages=messages,
            breakdown=breakdown,
            threshold=threshold,
            before_tokens=breakdown['total'],
            after_tokens=breakdown['total'],
        )
    result.breakdown['threshold'] = threshold
    result.breakdown['percent'] = round((result.after_tokens / threshold) * 100) if threshold > 0 else 0
    result.breakdown['source'] = 'estimated'
    result.breakdown['categories'] = {key: result.breakdown.get(key, 0) for key in CATEGORY_KEYS}
    if context_window:
        result.breakdown['context_window'] = context_window
    if output_reserve:
        result.breakdown['output_reserve'] = output_reserve
    if config['enable'] and chat_id and user_id and not internal_task:
        source_ids = [
            message.get(SOURCE_MESSAGE_ID_KEY) or message.get('id')
            for message in messages
            if isinstance(message, dict) and (message.get(SOURCE_MESSAGE_ID_KEY) or message.get('id'))
        ]
        try:
            archived = await get_archive_stats(
                chat_id,
                user_id,
                metadata=metadata,
                message_ids=[str(item) for item in source_ids] if source_ids else None,
            )
        except Exception:
            log.debug('Unable to read chat archive stats', exc_info=True)
            archived = None
        if archived:
            result.breakdown['archived'] = archived
    return result


async def apply_task_context_projection(
    form_data: dict,
    metadata: dict | None = None,
    model: dict | None = None,
) -> ProjectionResult:
    """Enforce context budget for internal task calls without touching chat archives."""
    task_metadata = dict(metadata or {})
    task_metadata.setdefault('task', 'internal')
    return await apply_context_projection(form_data, task_metadata, model)


def _model_system_prompt(model: dict | None) -> str:
    info = model.get('info') if isinstance(model, dict) and isinstance(model.get('info'), dict) else {}
    params = info.get('params') if isinstance(info.get('params'), dict) else {}
    value = params.get('system')
    return value if isinstance(value, str) else ''


async def apply_summary_checkpoint(messages: list[dict], metadata: dict | None = None) -> tuple[list[dict], str | None]:
    config = await _load_config()
    if not config['enable']:
        return messages, None

    system_messages = [messages[0]] if messages and messages[0].get('role') == 'system' else []
    messages = messages[1:] if system_messages else messages

    user_keep_turns = resolve_user_keep_turns(config.get('user_keep_turns', 0), metadata)
    messages, summary = _apply_latest_summary_checkpoint(messages, user_keep_turns)
    return [*system_messages, *messages], summary


def _protected_user_message_ids(messages: list[dict], user_keep_turns: int) -> set[int]:
    user_messages = [message for message in messages if message.get('role') == 'user']
    protected = user_messages[-user_keep_turns:] if user_keep_turns > 0 else user_messages
    return {id(message) for message in protected}


def _parts_text(parts: Any) -> str:
    if isinstance(parts, str):
        return parts
    if isinstance(parts, list):
        return '\n'.join(_parts_text(part) for part in parts)
    if isinstance(parts, dict):
        return _parts_text(parts.get('text') or parts.get('content') or parts.get('summary') or '')
    return ''


def _call_names_from_output(output: list) -> dict[str, str]:
    names: dict[str, str] = {}
    for item in output:
        if isinstance(item, dict) and item.get('type') == 'function_call':
            call_id = item.get('call_id')
            name = item.get('name')
            if call_id and name:
                names[str(call_id)] = str(name)
    return names


def _inline_ref_info(text: str, tool_name: str | None) -> dict[str, Any] | None:
    stub = extract_archive_stub(text)
    if stub:
        match = ARCHIVE_STUB_RE.search(stub)
        if match:
            return {
                'ref': match.group(1),
                'tool_name': tool_name,
                'chars': len(text),
                'line_count': count_archive_lines(text),
            }
    footer = extract_archive_footer_attrs(text)
    if footer and footer.get('ref'):
        clean = strip_archive_footer(text)
        try:
            chars = int(footer.get('chars') or 0) or len(clean)
        except (TypeError, ValueError):
            chars = len(clean)
        try:
            lines = int(footer.get('lines') or 0) or count_archive_lines(clean)
        except (TypeError, ValueError):
            lines = count_archive_lines(clean)
        return {'ref': footer['ref'], 'tool_name': tool_name, 'chars': chars, 'line_count': lines}
    return None


async def _ensure_compacted_archive_refs(
    chat_id: str | None,
    user_id: str | None,
    messages: list[dict],
) -> dict[str, dict[str, Any]]:
    """Collect existing archive refs for tool outputs and archive unarchived ones above threshold."""
    refs_by_call_id: dict[str, dict[str, Any]] = {}
    candidates: list[dict[str, Any]] = []
    lookup_call_ids: list[str] = []

    for message in messages:
        output = message.get('output')
        if not isinstance(output, list):
            continue
        call_names = _call_names_from_output(output)
        message_id = message.get('id')
        for item in output:
            if not isinstance(item, dict) or item.get('type') != 'function_call_output':
                continue
            call_id = str(item.get('call_id') or '')
            tool_name = call_names.get(call_id, '')
            text = _parts_text(item.get('output') or item.get('content')).strip()
            if not text:
                continue
            inline = _inline_ref_info(text, tool_name or None)
            if inline and call_id:
                refs_by_call_id[call_id] = inline
                continue
            if call_id:
                lookup_call_ids.append(call_id)
            if len(text) >= TOOL_OUTPUT_ARCHIVE_MIN_CHARS and tool_name not in ARCHIVE_EXEMPT_TOOLS:
                candidates.append(
                    {
                        'kind': 'tool_result',
                        'content': text,
                        'message_id': str(message_id) if message_id else None,
                        'call_id': call_id or None,
                        'tool_name': tool_name or None,
                        'title': f'{tool_name} output' if tool_name else 'Tool output',
                        'summary': summarize_archive_text(text, max_chars=120),
                        'source_key': call_id or '',
                    }
                )

    if not chat_id or not user_id:
        return refs_by_call_id

    if lookup_call_ids and hasattr(ChatContextArchives, 'get_by_call_ids'):
        try:
            existing = await ChatContextArchives.get_by_call_ids(chat_id, user_id, lookup_call_ids)
        except Exception:
            existing = {}
        for call_id, entry in existing.items():
            refs_by_call_id.setdefault(
                call_id,
                {
                    'ref': entry.ref,
                    'tool_name': entry.tool_name,
                    'chars': entry.chars,
                    'line_count': entry.line_count,
                    'summary': entry.summary,
                },
            )

    to_persist = [item for item in candidates if not item.get('call_id') or item['call_id'] not in refs_by_call_id]
    if to_persist:
        try:
            persisted = await persist_archive_items(chat_id, user_id, to_persist)
        except Exception:
            log.debug('Unable to archive tool outputs during compaction', exc_info=True)
            persisted = []
        for entry in persisted:
            call_id = entry.get('call_id')
            if call_id:
                refs_by_call_id[str(call_id)] = {
                    'ref': entry['ref'],
                    'tool_name': entry.get('tool_name'),
                    'chars': entry.get('chars', 0),
                    'line_count': entry.get('line_count'),
                    'summary': entry.get('summary'),
                }

    return refs_by_call_id


def _build_agentic_digest(
    message: dict,
    max_chars: int = 12000,
    refs_by_call_id: dict[str, dict[str, Any]] | None = None,
) -> str:
    refs_by_call_id = refs_by_call_id or {}
    lines = []
    for item in message.get('output') or []:
        if not isinstance(item, dict):
            continue
        item_type = item.get('type')
        if item_type == 'reasoning':
            text = _parts_text(item.get('summary') or item.get('content')).strip()
            if text:
                lines.append(f'[reasoning] {text[:2000]}')
        elif item_type == 'function_call':
            arguments = item.get('arguments', '')
            if not isinstance(arguments, str):
                arguments = JSONCodec.dumps(arguments, ensure_ascii=False)
            lines.append(f'[tool_call] {item.get("name", "")}({arguments[:2000]})')
        elif item_type == 'function_call_output':
            text = _parts_text(item.get('output') or item.get('content')).strip()
            if text:
                call_id = str(item.get('call_id') or '')
                ref_info = refs_by_call_id.get(call_id)
                tag = ''
                if ref_info and ref_info.get('ref'):
                    tag = f' {make_tool_archive_footer(ref_info)}'
                    text = strip_archive_footer(text)
                lines.append(f'[tool_result]{tag} {text[:2000]}')
    digest = '\n'.join(lines)
    if len(digest) > max_chars:
        digest = f'{digest[:max_chars]}\n[truncated {len(digest) - max_chars} characters]'
    return digest


def _annotate_compacted_messages(
    compacted: list[dict],
    refs_by_call_id: dict[str, dict[str, Any]],
) -> list[dict]:
    annotated: list[dict] = []
    for message in compacted:
        if message.get('role') == 'assistant' and message.get('output'):
            digest = _build_agentic_digest(message, max_chars=4000, refs_by_call_id=refs_by_call_id)
            if digest:
                base_content = get_content_from_message(message) or ''
                combined = f'{base_content}\n[Agentic workflow]\n{digest}' if base_content else digest
                annotated.append({**message, 'content': combined})
                continue
        annotated.append(message)
    return annotated


async def compact_chat_branch(request, user, chat: Any, model_id: str, models: dict) -> dict:
    config = await _load_config()
    if not config['enable']:
        return {'ok': True, 'compacted': False, 'reason': 'disabled'}

    chat_data = chat.chat or {}
    history = chat_data.get('history') or {}
    current_id = getattr(chat, 'current_message_id', None) or history.get('currentId')
    if not current_id:
        current_id = chat_data.get('currentId') or chat_data.get('branchPointMessageId')
    if not current_id and isinstance(chat_data.get('messages'), list) and chat_data['messages']:
        current_id = chat_data['messages'][-1].get('id')
    if not current_id:
        return {'ok': True, 'compacted': False, 'reason': 'empty'}

    messages_map = await Chats.get_messages_map_by_chat_id(chat.id)
    if not messages_map:
        messages_map = history.get('messages') or {}

    # A summary on an empty reply would be left out of the next request along with the reply.
    while current_id and is_empty_reply(messages_map.get(current_id) or {}):
        current_id = messages_map[current_id].get('parentId')
    if not current_id:
        return {'ok': True, 'compacted': False, 'reason': 'empty'}

    params = ((chat.chat or {}).get('params') or {}) if isinstance(chat.chat, dict) else {}
    metadata = {'params': params, 'chat_id': chat.id, 'model': models.get(model_id)}
    user_keep_turns = resolve_user_keep_turns(config.get('user_keep_turns', 0), metadata)
    history, summary = _apply_latest_summary_checkpoint(get_message_list(messages_map, current_id), user_keep_turns)
    if len(history) < 2:
        return {'ok': True, 'compacted': False, 'reason': 'too_short'}

    checkpoint = history[-1]
    compacted_history = history[:-1]
    protected_user_ids = _protected_user_message_ids(history, user_keep_turns)
    compacted = [message for message in compacted_history if id(message) not in protected_user_ids]
    user_id = (
        getattr(user, 'id', None)
        or (user.get('id') if isinstance(user, dict) else None)
        or getattr(chat, 'user_id', None)
    )
    scan_targets = (
        [*compacted, checkpoint] if checkpoint.get('role') == 'assistant' and checkpoint.get('output') else compacted
    )
    refs_by_call_id = await _ensure_compacted_archive_refs(chat.id, user_id, scan_targets)
    compacted = _annotate_compacted_messages(compacted, refs_by_call_id)
    if checkpoint.get('role') == 'assistant' and checkpoint.get('output'):
        digest = _build_agentic_digest(checkpoint, refs_by_call_id=refs_by_call_id)
        if digest:
            compacted.append({'role': 'assistant', 'content': f'[Compacted agentic workflow]\n{digest}'})
    if not compacted:
        return {'ok': True, 'compacted': False, 'reason': 'too_short'}

    ctx_id = await resolve_chat_ctx_id(chat.id) or chat.id
    new_summary = await _generate_summary(
        request,
        user,
        model_id,
        models,
        compacted,
        [checkpoint],
        summary,
        config['prompt_template'],
        extra_metadata={'chat_id': chat.id, 'ctx_id': ctx_id},
    )
    compact_agentic = checkpoint.get('role') == 'assistant' and bool(checkpoint.get('output'))
    checkpoint_update = {
        'contextSummary': new_summary,
        'contextSummaryReplyId': None,
        'contextSummaryCompactAgentic': compact_agentic,
    }
    await Chats.upsert_message_to_chat_by_id_and_message_id(chat.id, current_id, checkpoint_update, touch=False)

    dropped_count = sum(1 for message in compacted_history if id(message) not in protected_user_ids)
    return {
        'ok': True,
        'compacted': True,
        'dropped_messages': dropped_count,
        'kept_messages': len(history) - dropped_count,
        'summary_chars': len(new_summary),
    }


async def _load_config() -> dict:
    values = await Config.get_many(
        'chat.context_compaction.enable',
        'chat.context_compaction.token_threshold',
        'chat.context_compaction.token_cap',
        'chat.context_compaction.user_keep_turns',
        'chat.context_compaction.prompt_template',
    )
    token_threshold = _parse_positive_int(values.get('chat.context_compaction.token_threshold')) or 80000
    return {
        'enable': bool(values.get('chat.context_compaction.enable', False)),
        'token_threshold': token_threshold,
        'token_cap': _parse_positive_int(values.get('chat.context_compaction.token_cap')) or token_threshold,
        'user_keep_turns': _parse_non_negative_int(values.get('chat.context_compaction.user_keep_turns')),
        'prompt_template': values.get('chat.context_compaction.prompt_template', '') or '',
    }


def _parse_positive_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _parse_non_negative_int(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)


def _model_reasoning_format(model: dict | None) -> str | None:
    model = model or {}
    provider = model.get('provider', '')
    if model.get('owned_by') == 'ollama':
        return 'thinking'
    if provider == 'llama.cpp':
        return 'reasoning_content'
    if provider in ('vllm', 'openrouter'):
        return 'reasoning'
    return None


def _format_attached_files(files: list) -> str:
    tags = []
    for file in files:
        if not isinstance(file, dict):
            continue
        url = file.get('url')
        if isinstance(url, str) and url.startswith('data:'):
            continue
        if not url and file.get('type') not in ('chat', 'note', 'canvas', 'artifact', 'collection'):
            continue
        attrs = {
            'type': file.get('type', 'file'),
            'id': file.get('id') or url,
            **{key: file[key] for key in ('url', 'path', 'content_type', 'name') if file.get(key) is not None},
        }
        encoded = ' '.join(
            f'{key}="{str(value).replace(chr(34), "&quot;")}"' for key, value in attrs.items() if value is not None
        )
        tags.append(f'<file {encoded}/>')
    return '<attached_files>\n' + '\n'.join(tags) + '\n</attached_files>\n\n' if tags else ''


def _stored_user_message_for_request(message: dict) -> dict:
    result = {'role': 'user', 'content': message.get('content', '')}
    files = message.get('files') or []
    if not isinstance(files, list) or not files:
        return result
    image_files = [
        file
        for file in files
        if isinstance(file, dict)
        and (file.get('type') == 'image' or str(file.get('content_type', '')).startswith('image/'))
    ]
    if image_files and isinstance(result['content'], str):
        parts = [{'type': 'text', 'text': result['content']}]
        parts.extend(
            {'type': 'image_url', 'image_url': {'url': file['url']}} for file in image_files if file.get('url')
        )
        result['content'] = parts
    tag_context = _format_attached_files(files)
    if tag_context:
        if isinstance(result['content'], list):
            result['content'] = [{'type': 'text', 'text': tag_context}, *result['content']]
        else:
            result['content'] = tag_context + str(result.get('content') or '')
    return result


def _stored_messages_to_request(
    messages: list[dict],
    model: dict | None,
    *,
    summary: str | None = None,
    system_prompt: str | None = None,
) -> list[dict]:
    reasoning_format = _model_reasoning_format(model)
    result = []
    if system_prompt:
        result.append({'role': 'system', 'content': system_prompt})
    for message in messages:
        role = message.get('role')
        if role == 'system':
            result.append({'role': 'system', 'content': message.get('content', '')})
        elif role == 'assistant' and isinstance(message.get('output'), list) and message.get('output'):
            converted = convert_output_to_messages(
                message['output'],
                raw=True,
                reasoning_format=reasoning_format,
                flatten_tool_images=True,
            )
            if converted:
                result.extend(converted)
            elif message.get('content'):
                result.append({'role': 'assistant', 'content': message.get('content', '')})
        elif role == 'user':
            result.append(_stored_user_message_for_request(message))
        else:
            clean = {
                key: message[key]
                for key in ('role', 'content', 'tool_calls', 'tool_call_id', 'name', 'files')
                if message.get(key) is not None
            }
            if clean:
                result.append(clean)
    if summary:
        result.append({'role': 'system', 'content': f'[CONVERSATION SUMMARY]\n{summary}'})
    return result


async def get_chat_context_usage(chat: Any, model_id: str | None = None, model: dict | None = None) -> dict | None:
    config = await _load_config()
    if not config['enable']:
        return None

    chat_data = chat.chat or {}
    history = chat_data.get('history') or {}
    current_id = getattr(chat, 'current_message_id', None) or history.get('currentId')
    if not current_id:
        current_id = chat_data.get('currentId') or chat_data.get('branchPointMessageId')
    if not current_id and isinstance(chat_data.get('messages'), list) and chat_data['messages']:
        current_id = chat_data['messages'][-1].get('id')

    # A chat created for an upload has no messages yet; its threshold is still needed.
    messages_map = await Chats.get_messages_map_by_chat_id(chat.id)
    messages = get_message_list(messages_map or history.get('messages') or {}, current_id)

    params = ((chat.chat or {}).get('params') or {}).copy()
    metadata = {'params': params, 'chat_id': getattr(chat, 'id', None), 'model': model}
    user_keep_turns = resolve_user_keep_turns(config.get('user_keep_turns', 0), metadata)
    messages, summary = _apply_latest_summary_checkpoint(messages, user_keep_turns)
    system_prompt = params.get('system') if isinstance(params.get('system'), str) else None
    request_messages = _stored_messages_to_request(
        messages,
        model,
        summary=summary,
        system_prompt=system_prompt,
    )
    form_data = {'messages': request_messages}
    try:
        projection = await apply_context_projection(
            form_data,
            metadata,
            model,
            model_system=_model_system_prompt(model),
        )
        breakdown = projection.breakdown
        message_ids = [
            str(message.get('id')) for message in messages if isinstance(message, dict) and message.get('id')
        ]
        try:
            archived = await get_archive_stats(
                getattr(chat, 'id', None),
                getattr(chat, 'user_id', None),
                message_ids=message_ids or None,
            )
        except Exception:
            log.debug('Unable to read chat archive stats', exc_info=True)
            archived = None
        if archived:
            breakdown = {**breakdown, 'archived': archived}
        return _build_context_usage(projection.after_tokens, projection.threshold, breakdown=breakdown)
    except ContextBudgetExceededError as error:
        detail = error.detail
        threshold = detail.get('threshold') or resolve_effective_threshold(
            config['token_threshold'], config['token_cap'], metadata, model
        )
        return _build_context_usage(detail.get('used', 0), threshold, budget_error=detail)


def _build_context_usage(
    tokens: int,
    threshold: int,
    *,
    breakdown: dict | None = None,
    budget_error: dict | None = None,
) -> dict:
    usage = {
        **(breakdown or {}),
        'tokens': tokens,
        'estimated_tokens': tokens,
        'threshold': threshold,
        'percent': round((tokens / threshold) * 100) if threshold > 0 else 0,
        'source': (breakdown or {}).get('source', 'estimated'),
    }
    if budget_error:
        usage['budget_error'] = budget_error
    return usage


def _get_context_summary_from_message(message: dict) -> str | None:
    value = message.get('contextSummary') or message.get('context_summary')
    return value if isinstance(value, str) and value.strip() else None


def _retained_protected_user_messages(prefix: list[dict], all_messages: list[dict], user_keep_turns: int) -> list[dict]:
    user_indices = [index for index, message in enumerate(all_messages) if message.get('role') == 'user']
    if user_keep_turns > 0:
        protected_user_indices = set(user_indices[-user_keep_turns:])
    else:
        protected_user_indices = set(user_indices)
    prefix_limit = len(prefix)
    return [message for index, message in enumerate(all_messages[:prefix_limit]) if index in protected_user_indices]


def _strip_agentic_output_items(output: list) -> list:
    return [item for item in output or [] if isinstance(item, dict) and item.get('type') == 'message']


def _apply_latest_summary_checkpoint(messages: list[dict], user_keep_turns: int = 0) -> tuple[list[dict], str | None]:
    for idx in range(len(messages) - 1, -1, -1):
        message = messages[idx]
        if value := _get_context_summary_from_message(message):
            # Rerun without the summary so a tool-loop reply keeps its mid-turn trim.
            if message.get('output'):
                [trimmed_message], _ = _apply_latest_summary_checkpoint(
                    [{**message, 'contextSummary': None, 'context_summary': None}],
                    user_keep_turns,
                )
                output = trimmed_message['output']
                if message.get('contextSummaryCompactAgentic'):
                    output = _strip_agentic_output_items(output)
                message = {**message, 'output': output}
            retained_prefix = _retained_protected_user_messages(messages[:idx], messages, user_keep_turns)
            # A reply compacted on demand, and replies counted before the summary, carry the replaced history's usage.
            messages = [*retained_prefix, message, *messages[idx + 1 :]]
            idx = next(
                (
                    position
                    for position, earlier_message in enumerate(messages)
                    if earlier_message.get('id') == message.get('contextSummaryReplyId')
                ),
                0,
            )
            return [
                {key: item for key, item in earlier_message.items() if key != 'usage'}
                for earlier_message in messages[: idx + 1]
            ] + messages[idx + 1 :], value

        marker = next(
            (
                item
                for item in reversed(message.get('output') or [])
                if item.get('type') == 'open_webui:context_compaction' and item.get('summary')
            ),
            None,
        )
        if not marker:
            continue

        # A tool-loop checkpoint can retain output from an earlier reply.
        for cut_idx in range(idx, -1, -1):
            output = messages[cut_idx].get('output') or []
            start = next(
                (
                    position
                    for position, item in enumerate(output)
                    if item.get('type') == 'function_call' and item.get('call_id') == marker['call_id']
                ),
                None,
            )
            if start is None:
                # A summary saved inside the retained rounds was written after this marker.
                if cut_idx < idx and _get_context_summary_from_message(messages[cut_idx]):
                    break
            else:
                while start and output[start - 1].get('type') != 'function_call_output':
                    start -= 1
                # No model call answered after the compaction, so this usage predates it.
                if message['output'][-1] is marker:
                    messages = [
                        {key: value for key, value in earlier_message.items() if key != 'usage'}
                        for earlier_message in messages[: idx + 1]
                    ] + messages[idx + 1 :]
                leading = messages[max(0, cut_idx - 1) : cut_idx]
                leading_ids = {id(entry) for entry in leading}
                retained = [
                    entry
                    for entry in _retained_protected_user_messages(messages[:cut_idx], messages, user_keep_turns)
                    if id(entry) not in leading_ids
                ]
                return [
                    *retained,
                    *leading,
                    {
                        **messages[cut_idx],
                        'output': [
                            item for item in output[start:] if item.get('type') != 'open_webui:context_compaction'
                        ],
                    },
                    *messages[cut_idx + 1 :],
                ], marker['summary']

    return messages, None


def _valid_summary(text: str, require_structure: bool) -> bool:
    text = text.strip()
    if not text:
        return False
    if not require_structure:
        return True
    if len(text) < 20:
        return False
    normalized = text.lower()
    present = sum(1 for heading in SUMMARY_REQUIRED_HEADINGS if heading.lower() in normalized)
    return present >= 4


def _prepare_summary_message(message: dict, max_chars: int = 8000) -> dict:
    content = get_content_from_message(message) or ''
    if not isinstance(content, str):
        content = str(content)
    tool_calls = message.get('tool_calls') or []
    if not tool_calls and message.get('output'):
        tool_calls = [
            call
            for converted in convert_output_to_messages(message.get('output'))
            for call in converted.get('tool_calls') or []
        ]
    if tool_calls:
        calls = []
        for call in tool_calls:
            if not isinstance(call, dict):
                continue
            function = call.get('function') if isinstance(call.get('function'), dict) else {}
            name = function.get('name') or call.get('name', '')
            arguments = function.get('arguments') or call.get('arguments', '')
            if not isinstance(arguments, str):
                arguments = JSONCodec.dumps(arguments, ensure_ascii=False)
            calls.append(f'{name}({arguments[:1500]})')
        content = f'{content}\n[TOOL CALLS] ' + '; '.join(calls)
    if len(content) > max_chars:
        content = f'{content[:max_chars]}\n[truncated {len(content) - max_chars} characters]'
    return {**message, 'content': content}


def _collect_archived_references_text(messages: list[dict], max_items: int = 30) -> str:
    seen: dict[str, str] = {}
    for message in messages:
        content = message.get('content')
        if not isinstance(content, str) or not content:
            continue
        for pattern in (ARCHIVE_STUB_RE, ARCHIVE_FOOTER_RE):
            for match in pattern.finditer(content):
                ref = match.group(1)
                if ref and ref not in seen:
                    seen[ref] = match.group(0)
                    if len(seen) >= max_items:
                        break
            if len(seen) >= max_items:
                break
        if len(seen) >= max_items:
            break
    if not seen:
        return '(none)'
    return '\n'.join(f'- {tag}' for tag in seen.values())


async def _generate_summary(
    request,
    user,
    model_id: str,
    models: dict,
    compacted: list[dict],
    messages: list[dict],
    summary: str | None,
    summary_prompt_template: str,
    extra_metadata: dict | None = None,
) -> str:
    from open_webui.utils.chat import generate_chat_completion
    from open_webui.utils.models import add_tether_model

    models = await add_tether_model(request, user, model_id, models)

    task_config = await Config.get_many(
        'system_model.params',
        'chat.context_compaction.model',
    )
    context_compaction_model = task_config.get('chat.context_compaction.model')
    compaction_model_id = context_compaction_model if context_compaction_model in models else model_id
    if compaction_model_id not in models:
        raise HTTPException(
            status_code=400,
            detail={
                'code': 'context_compaction_failed',
                'message': 'Context compaction failed: no available model for summary generation.',
            },
        )

    config = await _load_config()
    summary_model = models.get(compaction_model_id)
    summary_threshold = resolve_effective_threshold(
        config['token_threshold'], config['token_cap'], {'params': {}}, summary_model
    )
    summary_model_system = _model_system_prompt(summary_model)

    using_default_template = not summary_prompt_template.strip()
    summary_prompt_template = summary_prompt_template.strip() or DEFAULT_CONTEXT_COMPACTION_PROMPT
    summary_prompt_template = await prompt_template(summary_prompt_template, user)
    prepared_compacted = [_prepare_summary_message(message) for message in compacted]
    prepared_messages = [_prepare_summary_message(message) for message in messages]

    async def render_prompt(compacted_messages: list[dict]) -> str:
        all_messages = [*compacted_messages, *prepared_messages]
        prompt = replace_prompt_variable(summary_prompt_template, get_last_user_message(all_messages) or '')
        prompt = replace_messages_variable(prompt, all_messages)
        prompt = replace_messages_variable(prompt, compacted_messages, 'COMPACTED_MESSAGES')
        prompt = replace_messages_variable(prompt, prepared_messages, 'RECENT_MESSAGES')
        archived_refs_text = _collect_archived_references_text(compacted_messages)
        return prompt_variables_template(
            prompt,
            {
                '{{PREVIOUS_SUMMARY}}': summary or '',
                '{{ARCHIVED_REFERENCES}}': archived_refs_text,
            },
        )

    def prompt_tokens(prompt: str) -> int:
        return estimate_request_breakdown([{'role': 'user', 'content': prompt}], None, summary_model_system)['total']

    prompt = await render_prompt(prepared_compacted)
    if prompt_tokens(prompt) > summary_threshold:
        # Keep the newest compacted entries that fit the summary model budget.
        low, high, best_prompt = 0, len(prepared_compacted), None
        while low <= high:
            mid = (low + high) // 2
            candidate = prepared_compacted[-mid:] if mid else []
            candidate_prompt = await render_prompt(candidate)
            if prompt_tokens(candidate_prompt) <= summary_threshold:
                best_prompt = candidate_prompt
                low = mid + 1
            else:
                high = mid - 1
        if best_prompt is None:
            raise HTTPException(
                status_code=400,
                detail={
                    'code': 'context_compaction_failed',
                    'message': 'Context compaction failed: the summary request exceeds the compaction model budget.',
                },
            )
        prompt = best_prompt

    system_model_params = task_config.get('system_model.params') or {}
    if not isinstance(system_model_params, dict):
        system_model_params = {}
    system_model_params = {
        key: value for key, value in system_model_params.items() if value is not None and value != ''
    }
    metadata = {
        **(request.state.metadata if hasattr(request.state, 'metadata') else {}),
        **{key: value for key, value in (extra_metadata or {}).items() if value},
        'task': 'context_compaction',
    }
    payload = {
        'model': compaction_model_id,
        'messages': [{'role': 'user', 'content': prompt}],
        'stream': False,
        'metadata': metadata,
    }
    payload = apply_params_to_form_data(payload, models[compaction_model_id], system_model_params)
    try:
        response = await generate_chat_completion(request, form_data=payload, user=user)
    except Exception as exc:
        log.exception('Context compaction summary request failed')
        raise HTTPException(
            status_code=400,
            detail={
                'code': 'context_compaction_failed',
                'message': 'Context compaction failed: the summary model request did not complete.',
            },
        ) from exc
    text = _response_text(response).strip()
    if _valid_summary(text, using_default_template):
        return text
    raise HTTPException(
        status_code=400,
        detail={
            'code': 'context_compaction_failed',
            'message': 'Context compaction failed: the summary model returned an empty or invalid summary.',
        },
    )


def _response_text(response: Any) -> str:
    if isinstance(response, list) and len(response) == 1:
        response = response[0]

    if isinstance(response, JSONResponse):
        try:
            response = JSONCodec.loads(response.body.decode('utf-8', 'replace'))
        except Exception:
            return ''

    if not isinstance(response, dict):
        return ''

    choices = response.get('choices') or []
    if choices:
        message = choices[0].get('message') or {}
        if message.get('tool_calls'):
            return ''
        return message.get('content') or message.get('reasoning_content') or ''

    parts = []
    for item in response.get('output') or []:
        for content in item.get('content') or []:
            if isinstance(content, dict):
                parts.append(content.get('text') or content.get('content') or '')
    return '\n'.join(part for part in parts if part)
