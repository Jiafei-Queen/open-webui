import pytest
from open_webui.utils import context_compaction
from open_webui.utils.context_compaction import (
    _apply_latest_summary_checkpoint,
    _valid_summary,
    apply_context_projection,
)
from open_webui.utils.context_projection import (
    ASSISTANT_OMITTED_PLACEHOLDER,
    USER_OMITTED_PLACEHOLDER,
    ContextBudgetExceededError,
    estimate_request_breakdown,
    project_request,
    resolve_effective_threshold,
    resolve_user_keep_turns,
)


def _assert_totals(breakdown):
    categories = [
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
    ]
    assert breakdown['total'] == sum(breakdown[key] for key in categories)
    assert breakdown['conversation'] == sum(
        breakdown[key]
        for key in (
            'user_messages',
            'attachments',
            'images',
            'assistant_replies',
            'reasoning',
            'tool_calls',
            'tool_results',
            'other',
        )
    )


def test_breakdown_classifies_categories_and_media_without_base64_length():
    messages = [
        {'role': 'system', 'content': 'system prompt'},
        {'role': 'system', 'content': '[CONVERSATION SUMMARY]\n## Objective\nold work'},
        {
            'role': 'user',
            'content': [
                {
                    'type': 'text',
                    'text': 'hello <attached_files>\n<file name="a.txt" id="f1"/>\n</attached_files>',
                },
                {
                    'type': 'image_url',
                    'image_url': {'url': 'data:image/png;base64,' + 'A' * 200_000},
                },
            ],
        },
        {
            'role': 'assistant',
            'content': 'visible reply',
            'reasoning_content': 'r' * 400,
            'tool_calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 'run', 'arguments': '{"cmd":"ls"}'}}],
        },
        {'role': 'tool', 'tool_call_id': 'c1', 'content': 'tool output'},
    ]

    breakdown = estimate_request_breakdown(messages, tools=[{'type': 'function'}], model_system='model system')

    assert breakdown['system'] > 0
    assert breakdown['tools'] > 0
    assert breakdown['summary'] > 0
    assert breakdown['user_messages'] > 0
    assert breakdown['attachments'] > 0
    assert breakdown['images'] == 1000
    assert breakdown['assistant_replies'] > 0
    assert breakdown['reasoning'] == 100
    assert breakdown['tool_calls'] > 0
    assert breakdown['tool_results'] > 0
    _assert_totals(breakdown)


def test_effective_threshold_is_capped_by_model_window_and_output_reserve():
    model = {'info': {'params': {}}}
    metadata = {'params': {'compact_token_threshold': 9000, 'num_ctx': 8192}}

    assert resolve_effective_threshold(10000, 20000, metadata, model) == 4096

    metadata['params']['max_tokens'] = 1000
    assert resolve_effective_threshold(10000, 20000, metadata, model) == 7192

    metadata['params'].pop('num_ctx')
    assert resolve_effective_threshold(10000, 20000, metadata, model) == 9000
    assert resolve_effective_threshold(10000, 8000, {'params': {}}, model) == 8000


def test_user_keep_turns_override_and_default():
    assert resolve_user_keep_turns(0, {'params': {}}) == 0
    assert resolve_user_keep_turns(3, {'params': {}}) == 3
    assert resolve_user_keep_turns(3, {'params': {'compact_user_keep_turns': 1}}) == 1
    assert resolve_user_keep_turns(3, {'params': {'compact_user_keep_turns': -2}}) == 0


def test_protected_user_content_over_threshold_raises_structured_budget_error():
    messages = [
        {'role': 'system', 'content': 's' * 400},
        {
            'role': 'user',
            'content': [
                {'type': 'text', 'text': 'see attachment'},
                {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}},
            ],
        },
    ]

    with pytest.raises(ContextBudgetExceededError) as caught:
        project_request(messages, threshold=1000, user_keep_turns=0)

    detail = caught.value.detail
    assert detail['code'] == 'context_budget_exceeded'
    assert detail['threshold'] == 1000
    assert detail['used'] > 1000
    assert detail['excess'] == detail['used'] - 1000
    assert detail['largest_attachments'][0]['kind'] == 'image'
    assert 'message' in detail and 'threshold' in detail['message']


def test_projection_elides_old_agentic_workflow_and_keeps_protected_users():
    messages = [
        {'role': 'system', 'content': 'system prompt'},
        {'role': 'user', 'content': 'first user content'},
        {
            'role': 'assistant',
            'content': None,
            'reasoning_content': 'r' * 4000,
            'tool_calls': [{'id': 'old-call', 'type': 'function', 'function': {'name': 'run', 'arguments': '{}'}}],
        },
        {'role': 'tool', 'tool_call_id': 'old-call', 'content': 'tool result ' * 2000},
        {'role': 'assistant', 'content': 'Visible first reply'},
        {'role': 'user', 'content': 'second user content'},
    ]

    result = project_request(messages, threshold=500, user_keep_turns=0)

    assert result.changed is True
    assert result.after_tokens <= result.threshold
    roles = [message['role'] for message in result.messages]
    assert roles == ['system', 'user', 'assistant', 'user']
    assert result.messages[1]['content'] == 'first user content'
    assert result.messages[3]['content'] == 'second user content'
    assert result.messages[2]['content'] == 'Visible first reply'
    assert not any(message.get('tool_calls') for message in result.messages)
    assert not any(message.get('reasoning_content') for message in result.messages)
    assert all(message.get('role') != 'tool' for message in result.messages)


def test_projection_stubs_old_assistant_replies_before_dropping_them():
    messages = [
        {'role': 'system', 'content': 'sys'},
        {'role': 'user', 'content': 'old user'},
        {'role': 'assistant', 'content': 'a' * 8000},
        {'role': 'user', 'content': 'latest user'},
    ]

    result = project_request(messages, threshold=300, user_keep_turns=0)

    assert result.after_tokens <= 300
    old_assistant = next(message for message in result.messages if message['role'] == 'assistant')
    assert old_assistant['content'] == ASSISTANT_OMITTED_PLACEHOLDER
    assert [message['content'] for message in result.messages if message['role'] == 'user'] == [
        'old user',
        'latest user',
    ]


def test_user_keep_turns_allows_old_user_content_to_be_omitted_but_keeps_latest():
    messages = [
        {'role': 'system', 'content': 'sys'},
        {
            'role': 'user',
            'content': [
                {'type': 'text', 'text': 'old user with big attachment'},
                {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}},
            ],
            'files': [{'id': 'f1', 'name': 'photo.png', 'type': 'image'}],
        },
        {'role': 'user', 'content': 'latest user message'},
    ]

    with pytest.raises(ContextBudgetExceededError):
        project_request(messages, threshold=400, user_keep_turns=0)

    result = project_request(messages, threshold=400, user_keep_turns=1)

    assert result.after_tokens <= 400
    users = [message for message in result.messages if message['role'] == 'user']
    assert users[0]['content'] == USER_OMITTED_PLACEHOLDER
    assert 'files' not in users[0]
    assert users[1]['content'] == 'latest user message'


def test_projection_keeps_recent_tool_round_intact():
    messages = [
        {'role': 'system', 'content': 'sys'},
        {'role': 'user', 'content': 'older question'},
        {
            'role': 'assistant',
            'content': None,
            'tool_calls': [{'id': 'old', 'type': 'function', 'function': {'name': 'run', 'arguments': '{}'}}],
        },
        {'role': 'tool', 'tool_call_id': 'old', 'content': 'x' * 8000},
        {'role': 'user', 'content': 'current question'},
        {
            'role': 'assistant',
            'content': None,
            'tool_calls': [{'id': 'current', 'type': 'function', 'function': {'name': 'run', 'arguments': '{}'}}],
        },
        {'role': 'tool', 'tool_call_id': 'current', 'content': 'recent result'},
    ]

    result = project_request(messages, threshold=500, user_keep_turns=0)

    assert result.after_tokens <= 500
    tool_ids = [message.get('tool_call_id') for message in result.messages if message.get('role') == 'tool']
    assert tool_ids == ['current']
    call_ids = [call['id'] for message in result.messages for call in message.get('tool_calls') or []]
    assert call_ids == ['current']


def test_summary_checkpoint_retains_protected_user_messages():
    messages = [
        {'id': 'u1', 'role': 'user', 'content': 'old user'},
        {'id': 'a1', 'role': 'assistant', 'content': 'old reply'},
        {
            'id': 'u2',
            'role': 'user',
            'content': 'new user',
            'contextSummary': 'summary',
            'contextSummaryReplyId': None,
        },
        {'id': 'a2', 'role': 'assistant', 'content': 'new reply'},
    ]

    retained, summary = _apply_latest_summary_checkpoint(messages, 0)
    assert summary == 'summary'
    assert [message['id'] for message in retained] == ['u1', 'u2', 'a2']

    retained_one_turn, summary = _apply_latest_summary_checkpoint(messages, 1)
    assert summary == 'summary'
    assert [message['id'] for message in retained_one_turn] == ['u2', 'a2']


def test_manual_compaction_checkpoint_keeps_visible_reply_and_strips_agentic_output():
    messages = [
        {'id': 'u1', 'role': 'user', 'content': 'question'},
        {
            'id': 'a1',
            'role': 'assistant',
            'content': 'visible answer',
            'contextSummary': 'summary',
            'contextSummaryCompactAgentic': True,
            'output': [
                {'type': 'reasoning', 'summary': [{'text': 'thinking'}]},
                {'type': 'function_call', 'call_id': 'c1', 'name': 'run', 'arguments': '{}'},
                {'type': 'function_call_output', 'call_id': 'c1', 'output': 'result'},
                {
                    'type': 'message',
                    'role': 'assistant',
                    'content': [{'type': 'output_text', 'text': 'visible answer'}],
                },
            ],
        },
    ]

    retained, summary = _apply_latest_summary_checkpoint(messages, 0)

    assert summary == 'summary'
    assert retained[0]['id'] == 'u1'
    assert retained[1]['id'] == 'a1'
    assert [item['type'] for item in retained[1]['output']] == ['message']


def test_summary_validation_requires_structure_for_default_template():
    assert _valid_summary('short', True) is False
    assert _valid_summary('plain summary', False) is True
    structured = (
        '## Objective\nDo work\n## Requirements\nKeep users\n## Decisions\nUse archive\n## Next Move\nContinue\n'
    )
    assert _valid_summary(structured, True) is True


@pytest.mark.asyncio
async def test_apply_context_projection_updates_form_data_and_breakdown(monkeypatch):
    async def load_config():
        return {
            'enable': True,
            'token_threshold': 400,
            'token_cap': 400,
            'user_keep_turns': 0,
            'prompt_template': '',
        }

    monkeypatch.setattr(context_compaction, '_load_config', load_config)
    form_data = {
        'messages': [
            {'role': 'system', 'content': 'sys'},
            {'role': 'user', 'content': 'first user'},
            {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'c', 'function': {'name': 'x'}}]},
            {'role': 'tool', 'tool_call_id': 'c', 'content': 'z' * 4000},
            {'role': 'user', 'content': 'keep me'},
        ],
        'tools': [],
    }
    metadata = {'params': {}}

    result = await apply_context_projection(form_data, metadata, None)

    assert result.changed is True
    assert result.breakdown['threshold'] == 400
    assert result.breakdown['total'] <= 400
    assert [message['role'] for message in form_data['messages']] == ['system', 'user', 'user']
    assert form_data['messages'][1]['content'] == 'first user'
    assert form_data['messages'][2]['content'] == 'keep me'


@pytest.mark.asyncio
async def test_apply_context_projection_skips_budget_when_disabled(monkeypatch):
    async def load_config():
        return {
            'enable': False,
            'token_threshold': 10,
            'token_cap': 10,
            'user_keep_turns': 0,
            'prompt_template': '',
        }

    monkeypatch.setattr(context_compaction, '_load_config', load_config)
    form_data = {
        'messages': [
            {'role': 'system', 'content': 'sys'},
            {'role': 'user', 'content': 'x' * 400},
        ]
    }

    result = await apply_context_projection(form_data, {'params': {}}, None)

    assert result.changed is False
    assert len(form_data['messages']) == 2
    assert result.breakdown['total'] == result.before_tokens


@pytest.mark.asyncio
async def test_summary_failure_raises_instead_of_writing_fallback(monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    async def config_get_many(*keys):
        return {'chat.context_compaction.model': '', 'system_model.params': {}}

    async def add_tether_model(request, user, model_id, models):
        return models

    async def prompt_template(value, user):
        return value

    async def fake_generate_chat_completion(*args, **kwargs):
        return {'choices': [{'message': {'content': ''}}]}

    monkeypatch.setattr(context_compaction.Config, 'get_many', config_get_many)
    monkeypatch.setattr(context_compaction, 'prompt_template', prompt_template)
    monkeypatch.setattr('open_webui.utils.models.add_tether_model', add_tether_model)
    monkeypatch.setattr('open_webui.utils.chat.generate_chat_completion', fake_generate_chat_completion)

    request = SimpleNamespace(state=SimpleNamespace())
    with pytest.raises(HTTPException) as caught:
        await context_compaction._generate_summary(
            request,
            SimpleNamespace(id='u1'),
            'm1',
            {'m1': {}},
            [{'role': 'user', 'content': 'old'}],
            [{'role': 'assistant', 'content': 'kept'}],
            None,
            'custom summary instructions',
        )

    assert caught.value.detail['code'] == 'context_compaction_failed'


def test_projection_raises_when_current_tool_round_cannot_fit():
    messages = [
        {'role': 'system', 'content': 'sys'},
        {'role': 'user', 'content': 'question'},
        {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'c1', 'function': {'name': 'run'}}]},
        {'role': 'tool', 'tool_call_id': 'c1', 'content': 'x' * 4000},
    ]

    with pytest.raises(ContextBudgetExceededError) as caught:
        project_request(messages, threshold=200, user_keep_turns=0)

    detail = caught.value.detail
    assert detail['code'] == 'context_budget_exceeded'
    assert detail['reason'] == 'active_context_exceeds_threshold'
    assert detail['used'] > 200


def test_projection_keeps_current_tool_round_and_synthetic_tool_image():
    from open_webui.utils.context_projection import SYNTHETIC_MESSAGE_KEY

    messages = [
        {'role': 'system', 'content': 'sys'},
        {'role': 'user', 'content': 'old question'},
        {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'old', 'function': {'name': 'run'}}]},
        {'role': 'tool', 'tool_call_id': 'old', 'content': 'o' * 8000},
        {'role': 'user', 'content': 'current question'},
        {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'current', 'function': {'name': 'run'}}]},
        {'role': 'tool', 'tool_call_id': 'current', 'content': 'recent result'},
        {
            'role': 'user',
            'content': [
                {'type': 'text', 'text': 'Here are the images from the tool results above.'},
                {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}},
            ],
            SYNTHETIC_MESSAGE_KEY: 'tool_images',
        },
    ]

    result = project_request(messages, threshold=1400, user_keep_turns=0)

    tool_ids = [message.get('tool_call_id') for message in result.messages if message.get('role') == 'tool']
    call_ids = [call['id'] for message in result.messages for call in message.get('tool_calls') or []]
    assert tool_ids == ['current']
    assert call_ids == ['current']
    assert any(message.get(SYNTHETIC_MESSAGE_KEY) == 'tool_images' for message in result.messages)
    assert result.after_tokens <= result.threshold


def test_synthetic_user_messages_are_not_turns_or_protected_content():
    from open_webui.utils.context_projection import SYNTHETIC_MESSAGE_KEY

    old_user_content = 'old real user ' * 50
    messages = [
        {'role': 'system', 'content': 'sys'},
        {'role': 'user', 'content': old_user_content},
        {'role': 'user', 'content': 'retrieved ' * 1000, SYNTHETIC_MESSAGE_KEY: 'retrieval_context'},
        {'role': 'user', 'content': 'latest real user'},
    ]
    breakdown = estimate_request_breakdown(messages)
    assert breakdown['user_messages'] >= 180
    assert breakdown['other'] > 1000

    result = project_request(messages, threshold=300, user_keep_turns=0)
    assert result.after_tokens <= 300
    real_users = [message for message in result.messages if message.get('role') == 'user']
    assert [message['content'] for message in real_users] == [old_user_content, 'latest real user']
    assert not any(message.get(SYNTHETIC_MESSAGE_KEY) for message in result.messages)

    result_one = project_request(messages, threshold=100, user_keep_turns=1)
    users_one = [message for message in result_one.messages if message.get('role') == 'user']
    assert len(users_one) == 2
    assert users_one[0]['content'] == USER_OMITTED_PLACEHOLDER
    assert users_one[1]['content'] == 'latest real user'


def test_model_system_prompt_is_counted_once_when_already_in_messages():
    messages = [
        {'role': 'system', 'content': 'Base system\nModel system'},
        {'role': 'user', 'content': 'hi'},
    ]
    present = estimate_request_breakdown(messages, model_system='Model system')
    plain = estimate_request_breakdown(messages)
    assert present['system'] == plain['system']

    missing = estimate_request_breakdown([{'role': 'system', 'content': 'Base'}], model_system='Model system')
    without = estimate_request_breakdown([{'role': 'system', 'content': 'Base'}])
    assert missing['system'] > without['system']


@pytest.mark.asyncio
async def test_get_chat_context_usage_uses_projection_and_model_window(monkeypatch):
    from types import SimpleNamespace

    async def load_config():
        return {
            'enable': True,
            'token_threshold': 100000,
            'token_cap': 100000,
            'user_keep_turns': 0,
            'prompt_template': '',
        }

    async def get_messages(_chat_id):
        return {
            'm1': {'id': 'm1', 'parentId': None, 'role': 'user', 'content': 'hello'},
            'm2': {'id': 'm2', 'parentId': 'm1', 'role': 'assistant', 'content': 'hi'},
        }

    monkeypatch.setattr(context_compaction, '_load_config', load_config)
    monkeypatch.setattr(context_compaction.Chats, 'get_messages_map_by_chat_id', get_messages)
    chat = SimpleNamespace(id='chat-1', current_message_id='m2', chat={'params': {}})
    model = {'info': {'params': {'num_ctx': 8192}}}

    usage = await context_compaction.get_chat_context_usage(chat, model=model)

    assert usage['threshold'] == 4096
    assert usage['source'] == 'estimated'
    assert usage['tokens'] == usage['estimated_tokens']
    assert usage['user_messages'] > 0
    assert usage['assistant_replies'] > 0


def test_task_metadata_preserves_existing_chat_id_and_explicit_override():
    from types import SimpleNamespace

    from open_webui.routers.system_model import _build_task_metadata

    request = SimpleNamespace(state=SimpleNamespace(metadata={'chat_id': 'keep-chat', 'ctx_id': 'keep-ctx'}))
    metadata = _build_task_metadata(request, {'model': 'm1'}, 'title')
    assert metadata['chat_id'] == 'keep-chat'
    assert metadata['ctx_id'] == 'keep-ctx'

    overridden = _build_task_metadata(request, {'model': 'm1', 'chat_id': 'other-chat'}, 'title')
    assert overridden['chat_id'] == 'other-chat'
