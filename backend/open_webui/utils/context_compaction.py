from __future__ import annotations

import copy
import logging
import re
from itertools import takewhile
from typing import Any

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from open_webui.models.chats import Chats
from open_webui.models.config import Config
from open_webui.utils.chat_id import is_saved_chat_id
from open_webui.utils.context_projection import (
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

BASE64_DATA_URI_RE = re.compile(r'data:[\w/+.;=%-]*;base64,[A-Za-z0-9+/=]*')
# Not counted: our own bookkeeping, plus reasoning ciphertext whose length says nothing about its tokens.
OUTPUT_METADATA_KEYS = {
    'encrypted_content',
    'id',
    'original_arguments',
    'display_labels',
    'tool_id',
    'tool_type',
    'started_at',
    'ended_at',
    'duration',
}

DEFAULT_CONTEXT_COMPACTION_PROMPT = """### Task:
Summarize the conversation history being compacted out of the active chat context into a concise work ledger so the assistant can continue reliably.

### Instructions:
- Preserve the user's current objective, explicit requirements, constraints, and preferences.
- Preserve decisions already made, completed work, active work, blockers, next steps, and relevant files, commands, or results.
- Preserve exact identifiers, paths, commands, error strings, URLs, and important values.
- Do not rewrite or drop user requirements; only summarize the history that is leaving the active context.
- Be factual and specific. Do not invent details.
- Use these headings exactly:
  ## Objective
  ## Requirements
  ## Decisions
  ## Work State
  ## Next Move
  ## Relevant Files
  ## Important Context

### Previous Summary:
{{PREVIOUS_SUMMARY}}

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
    if config['enable']:
        result = project_request(
            messages,
            threshold=threshold,
            user_keep_turns=resolve_user_keep_turns(config.get('user_keep_turns', 0), metadata),
            tools=tools,
            model_system=model_system,
            context_window=context_window,
            output_reserve=output_reserve,
        )
        form_data['messages'] = result.messages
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
    if context_window:
        result.breakdown['context_window'] = context_window
    if output_reserve:
        result.breakdown['output_reserve'] = output_reserve
    return result


def _model_system_prompt(model: dict | None) -> str:
    info = model.get('info') if isinstance(model, dict) and isinstance(model.get('info'), dict) else {}
    params = info.get('params') if isinstance(info.get('params'), dict) else {}
    value = params.get('system')
    return value if isinstance(value, str) else ''


async def apply_summary_checkpoint(messages: list[dict]) -> tuple[list[dict], str | None]:
    config = await _load_config()
    if not config['enable']:
        return messages, None

    system_messages = [messages[0]] if messages and messages[0].get('role') == 'system' else []
    messages = messages[1:] if system_messages else messages

    messages, summary = _apply_latest_summary_checkpoint(messages, config.get('user_keep_turns', 0))
    return [*system_messages, *messages], summary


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

    history, summary = _apply_latest_summary_checkpoint(
        get_message_list(messages_map, current_id), config.get('user_keep_turns', 0)
    )
    compacted, messages = history[:-1], history[-1:]
    if not compacted:
        return {'ok': True, 'compacted': False, 'reason': 'too_short'}

    ctx_id = await resolve_chat_ctx_id(chat.id) or chat.id
    new_summary = await _generate_summary(
        request,
        None,
        user,
        model_id,
        models,
        compacted,
        messages,
        summary,
        config['prompt_template'],
        extra_metadata={'chat_id': chat.id, 'ctx_id': ctx_id},
    )
    checkpoint_update = {'contextSummary': new_summary, 'contextSummaryReplyId': None}
    if messages[0].get('role') == 'assistant' and messages[0].get('output'):
        # Projection keeps the visible reply while dropping its old agentic workflow.
        checkpoint_update['contextSummaryCompactAgentic'] = True
    await Chats.upsert_message_to_chat_by_id_and_message_id(chat.id, current_id, checkpoint_update, touch=False)

    return {
        'ok': True,
        'compacted': True,
        'dropped_messages': len(compacted),
        'kept_messages': len(messages),
        'summary_chars': len(new_summary),
    }


async def _load_config() -> dict:
    values = await Config.get_many(
        'chat.context_compaction.enable',
        'chat.context_compaction.token_threshold',
        'chat.context_compaction.token_cap',
        'chat.context_compaction.retention_percentage',
        'chat.context_compaction.user_keep_turns',
        'chat.context_compaction.prompt_template',
    )
    token_threshold = _parse_positive_int(values.get('chat.context_compaction.token_threshold')) or 80000
    return {
        'enable': bool(values.get('chat.context_compaction.enable', False)),
        'token_threshold': token_threshold,
        'token_cap': _parse_positive_int(values.get('chat.context_compaction.token_cap')) or token_threshold,
        'retention_percentage': _clamp_retention_percentage(values.get('chat.context_compaction.retention_percentage')),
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


def _clamp_retention_percentage(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = 40
    return min(50, max(10, parsed))


def _resolve_token_threshold(global_threshold: int, global_cap: int, metadata: dict, model: dict | None = None) -> int:
    return resolve_effective_threshold(global_threshold, global_cap, metadata, model)


def _usage_token_count(usage: dict) -> int:
    prompt_tokens = int(usage.get('prompt_tokens') or usage.get('prompt_eval_count') or 0)
    if not prompt_tokens and (usage.get('prompt_n') is not None or usage.get('cache_n') is not None):
        prompt_tokens = int(usage.get('prompt_n') or 0) + int(usage.get('cache_n') or 0)
    if not prompt_tokens:
        prompt_tokens = int(usage.get('input_tokens') or 0)

    completion_tokens = int(
        usage.get('completion_tokens')
        or usage.get('output_tokens')
        or usage.get('eval_count')
        or usage.get('predicted_n')
        or 0
    )
    return prompt_tokens + completion_tokens


async def get_chat_context_usage(chat: Any, model_id: str | None = None) -> dict | None:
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
    if model_id:
        params['model'] = model_id
    threshold = _resolve_token_threshold(config['token_threshold'], config['token_cap'], {'params': params})
    messages, summary = _apply_latest_summary_checkpoint(messages, config.get('user_keep_turns', 0))
    return _build_context_usage(_estimate_request_tokens(messages, '', summary), threshold)


def _build_context_usage(tokens: int, threshold: int) -> dict:
    return {
        'tokens': tokens,
        'estimated_tokens': tokens,
        'threshold': threshold,
        'percent': round((tokens / threshold) * 100) if threshold > 0 else 0,
        'source': 'estimated',
    }


def estimate_context_breakdown(form_data: dict, summary: str | None = None, model_system: str | None = None) -> dict:
    """Detailed token estimate for the final projected request."""
    breakdown = estimate_request_breakdown(form_data.get('messages') or [], form_data.get('tools'), model_system)
    if summary:
        summary_tokens = _estimate_tokens(f'[CONVERSATION SUMMARY]\n{summary}')
        if breakdown.get('summary', 0) == 0:
            breakdown['summary'] = summary_tokens
            breakdown['total'] += summary_tokens
            breakdown['estimated_tokens'] = breakdown['total']
    return breakdown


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


def _estimate_request_tokens(messages: list[dict], system_prompt: str, summary: str | None) -> int:
    """Tokens a request with these messages takes, counted from the latest reply that reports its usage."""
    for idx in range(len(messages) - 1, -1, -1):
        if tokens := _reported_tokens(messages[idx]):
            return tokens + _estimate_messages_tokens(messages[idx + 1 :])
    return _estimate_tokens(system_prompt) + _estimate_tokens(summary or '') + _estimate_messages_tokens(messages)


def _reported_tokens(message: dict) -> int:
    """Tokens the provider reported for this reply, or 0 when it reported none."""
    usage = message.get('usage') or (message.get('info') or {}).get('usage')
    if not isinstance(usage, dict) or not (tokens := _usage_token_count(usage)):
        return 0
    # Tool results that end the reply came back after the report, e.g. ones too long for the model to answer.
    outputs = takewhile(lambda item: item.get('type') == 'function_call_output', reversed(message.get('output') or []))
    return tokens + _estimate_output_tokens(list(outputs))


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


async def _generate_summary(
    request,
    form_data: dict | None,
    user,
    model_id: str,
    models: dict,
    compacted: list[dict],
    messages: list[dict],
    summary: str | None,
    summary_prompt_template: str,
    bypass_system_prompt: bool = False,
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
        raise ValueError('No available model for context compaction')

    using_default_template = not summary_prompt_template.strip()
    summary_prompt_template = summary_prompt_template.strip() or DEFAULT_CONTEXT_COMPACTION_PROMPT
    summary_prompt_template = await prompt_template(summary_prompt_template, user)
    boundary_prefix = _message_prefix(messages[0])
    has_unique_prefix = (
        boundary_prefix and sum(_message_prefix(message) == boundary_prefix for message in [*compacted, *messages]) == 1
    )
    # The text-only prompt formatter otherwise omits tool names and arguments.
    compacted, messages = list(compacted), list(messages)
    for group in (compacted, messages):
        for idx, message in enumerate(group):
            # Saved replies keep their tool calls as output items.
            tool_calls = message.get('tool_calls') or [
                call for m in convert_output_to_messages(message.get('output')) for call in m.get('tool_calls', [])
            ]
            if tool_calls:
                group[idx] = {
                    **message,
                    'content': f'{get_content_from_message(message) or ""}\n[TOOL CALLS] {JSONCodec.dumps(tool_calls)}',
                }

    async def render_prompt(template: str) -> str:
        all_messages = [*compacted, *messages]
        prompt = replace_prompt_variable(template, get_last_user_message(all_messages) or '')
        prompt = replace_messages_variable(prompt, all_messages)
        prompt = replace_messages_variable(prompt, compacted, 'COMPACTED_MESSAGES')
        prompt = replace_messages_variable(prompt, messages, 'RECENT_MESSAGES')
        return prompt_variables_template(prompt, {'{{PREVIOUS_SUMMARY}}': summary or ''})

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

    # Replaying the chat request unchanged lets the provider read the history from its prompt cache.
    # A repeated or transformed boundary cannot safely identify the history to discard.
    if (
        form_data
        and compaction_model_id == model_id
        and has_unique_prefix
        and sum(_message_prefix(message) == boundary_prefix for message in form_data['messages']) == 1
    ):
        prompt = await render_prompt(
            prompt_variables_template(
                summary_prompt_template,
                {
                    '{{COMPACTED_MESSAGES}}': (
                        'Every non-system message above before (excluding) the message beginning with '
                        f'"{boundary_prefix}".'
                    ),
                    '{{RECENT_MESSAGES}}': (
                        f'The message above beginning with "{boundary_prefix}" and every message after it.'
                    ),
                },
            )
        )
        payload = {
            'model': compaction_model_id,
            'messages': [*copy.deepcopy(form_data['messages']), {'role': 'user', 'content': prompt}],
            'stream': False,
            'metadata': metadata,
        }
        if form_data.get('tools'):
            payload['tools'] = copy.deepcopy(form_data['tools'])
        try:
            response = await generate_chat_completion(
                request,
                form_data=apply_params_to_form_data(payload, models[compaction_model_id], system_model_params),
                user=user,
                bypass_system_prompt=bypass_system_prompt,
            )
        except Exception:
            response = None
        text = _response_text(response).strip()
        if _valid_summary(text, using_default_template):
            return text

    prompt = await render_prompt(summary_prompt_template)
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


def _message_prefix(message: dict) -> str:
    content = get_content_from_message(message) or ' '.join(
        f'{tool_call["function"]["name"]}({tool_call["function"]["arguments"]})'
        for tool_call in message.get('tool_calls') or []
    )
    return content.strip()[:200]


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


def _estimate_messages_tokens(messages: list[dict]) -> int:
    total = 0
    for message in messages:
        total += 4
        content = message.get('content')
        if isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    total += _estimate_tokens(item)
                elif item.get('type') in {'image', 'image_url', 'input_audio', 'video_url'}:
                    total += 1000
                else:
                    total += _estimate_tokens(item.get('text') or item.get('content') or item)
        else:
            total += _estimate_tokens(content)

        total += _estimate_output_tokens(message.get('output'))
        total += _estimate_tokens(message.get('tool_calls'))
        files = message.get('files')
        if files:
            # Inline data is not part of the file tags sent to the model.
            total += _estimate_tokens(BASE64_DATA_URI_RE.sub('', JSONCodec.dumps(files, ensure_ascii=False)))
    return total


def _estimate_output_tokens(output: list | None) -> int:
    return _estimate_tokens(
        [
            {key: value for key, value in item.items() if key not in OUTPUT_METADATA_KEYS}
            if isinstance(item, dict)
            else item
            for item in output or []
        ]
        or None
    )


def _estimate_tokens(value: Any) -> int:
    if value is None:
        return 0

    if not isinstance(value, str):
        try:
            value = JSONCodec.dumps(value, ensure_ascii=False)
        except Exception:
            value = str(value)

    if not value:
        return 0

    return max(1, len(value) // 4)
