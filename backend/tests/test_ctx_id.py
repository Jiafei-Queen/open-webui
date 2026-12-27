from types import SimpleNamespace

import pytest
from open_webui.utils import context_compaction, ctx_id
from open_webui.utils.context_compaction import compact_chat_branch
from open_webui.utils.ctx_id import ensure_ctx_id, resolve_chat_ctx_id
from open_webui.utils.headers import parse_custom_headers


def _fake_request(state_metadata=None, ctx_id_value=None):
    state = SimpleNamespace()
    if state_metadata is not None:
        state.metadata = state_metadata
    if ctx_id_value is not None:
        state.ctx_id = ctx_id_value
    return SimpleNamespace(state=state)


@pytest.mark.asyncio
async def test_resolve_chat_ctx_id_uses_and_persists_chat_id(monkeypatch):
    rows = {'chat-a': SimpleNamespace(meta={})}
    persisted = {}

    async def get_metadata(chat_id):
        return rows.get(chat_id)

    async def set_ctx_id(chat_id, value):
        persisted[chat_id] = value

    monkeypatch.setattr(ctx_id.Chats, 'get_chat_metadata_by_id', get_metadata)
    monkeypatch.setattr(ctx_id.Chats, 'set_chat_ctx_id', set_ctx_id)

    assert await resolve_chat_ctx_id('chat-a') == 'chat-a'
    assert persisted == {'chat-a': 'chat-a'}


@pytest.mark.asyncio
async def test_resolve_chat_ctx_id_inherits_parent_through_forks_and_subagents(monkeypatch):
    rows = {
        'root': SimpleNamespace(meta={'ctx_id': 'root-ctx'}),
        'fork': SimpleNamespace(meta={'forked_from': 'root'}),
        'subagent': SimpleNamespace(meta={'parent_chat_id': 'fork'}),
    }
    persisted = {}

    async def get_metadata(chat_id):
        return rows.get(chat_id)

    async def set_ctx_id(chat_id, value):
        persisted[chat_id] = value

    monkeypatch.setattr(ctx_id.Chats, 'get_chat_metadata_by_id', get_metadata)
    monkeypatch.setattr(ctx_id.Chats, 'set_chat_ctx_id', set_ctx_id)

    assert await resolve_chat_ctx_id('subagent') == 'root-ctx'
    assert persisted == {'fork': 'root-ctx', 'subagent': 'root-ctx'}


@pytest.mark.asyncio
async def test_resolve_chat_ctx_id_keeps_stored_identity(monkeypatch):
    rows = {'fork': SimpleNamespace(meta={'ctx_id': 'stored-ctx', 'forked_from': 'root'})}

    async def get_metadata(chat_id):
        return rows.get(chat_id)

    async def set_ctx_id(chat_id, value):
        raise AssertionError('stored ctx_id must not be rewritten')

    monkeypatch.setattr(ctx_id.Chats, 'get_chat_metadata_by_id', get_metadata)
    monkeypatch.setattr(ctx_id.Chats, 'set_chat_ctx_id', set_ctx_id)

    assert await resolve_chat_ctx_id('fork') == 'stored-ctx'


@pytest.mark.asyncio
async def test_resolve_chat_ctx_id_keeps_non_saved_chat_ids(monkeypatch):
    async def get_metadata(chat_id):
        raise AssertionError('non-saved chats must not query the database')

    monkeypatch.setattr(ctx_id.Chats, 'get_chat_metadata_by_id', get_metadata)

    assert await resolve_chat_ctx_id('temporary:session:abc') == 'temporary:session:abc'
    assert await resolve_chat_ctx_id('channel:abc') == 'channel:abc'


@pytest.mark.asyncio
async def test_ensure_ctx_id_prefers_explicit_metadata(monkeypatch):
    async def resolve(chat_id):
        raise AssertionError('explicit ctx_id must win')

    monkeypatch.setattr(ctx_id, 'resolve_chat_ctx_id', resolve)

    request = _fake_request(state_metadata={'ctx_id': 'state-ctx', 'chat_id': 'chat-a'})
    metadata = {'ctx_id': 'explicit-ctx', 'chat_id': 'chat-a'}

    assert await ensure_ctx_id(request, metadata) == 'explicit-ctx'
    assert metadata['ctx_id'] == 'explicit-ctx'
    assert request.state.ctx_id == 'explicit-ctx'


@pytest.mark.asyncio
async def test_ensure_ctx_id_resolves_chat_context_and_updates_request(monkeypatch):
    async def resolve(chat_id):
        assert chat_id == 'fork-a'
        return 'root-ctx'

    monkeypatch.setattr(ctx_id, 'resolve_chat_ctx_id', resolve)

    request = _fake_request(state_metadata={'chat_id': 'fork-a'}, ctx_id_value='request-random')
    metadata = {'chat_id': 'fork-a'}

    assert await ensure_ctx_id(request, metadata) == 'root-ctx'
    assert metadata['ctx_id'] == 'root-ctx'
    assert request.state.ctx_id == 'root-ctx'
    assert request.state.metadata['ctx_id'] == 'root-ctx'


@pytest.mark.asyncio
async def test_ensure_ctx_id_generates_non_empty_fallback():
    request = _fake_request(ctx_id_value='request-fallback')
    metadata = {}

    assert await ensure_ctx_id(request, metadata) == 'request-fallback'
    assert metadata['ctx_id'] == 'request-fallback'

    generated = await ensure_ctx_id(_fake_request(), {})
    assert generated


def test_parse_custom_headers_renders_ctx_id_and_uppercase_alias():
    headers = parse_custom_headers(
        {'X-Context': '{{ctx_id}}', 'X-Context-Upper': '{{CTX_ID}}'},
        metadata={'ctx_id': 'ctx-123'},
    )

    assert headers == {'X-Context': 'ctx-123', 'X-Context-Upper': 'ctx-123'}


def test_parse_custom_headers_renders_non_empty_ctx_id_without_metadata():
    headers = parse_custom_headers({'X-Context': '{{ctx_id}}'}, metadata={'task': 'test'})

    assert headers['X-Context']
    assert '{{' not in headers['X-Context']


@pytest.mark.asyncio
async def test_manual_compaction_passes_chat_id_and_ctx_id(monkeypatch):
    async def load_config():
        return {'enable': True, 'prompt_template': ''}

    async def get_messages(_chat_id):
        return {
            'm1': {'id': 'm1', 'parentId': None, 'role': 'user', 'content': 'hello'},
            'm2': {'id': 'm2', 'parentId': 'm1', 'role': 'assistant', 'content': 'old reply'},
            'm3': {'id': 'm3', 'parentId': 'm2', 'role': 'user', 'content': 'next'},
            'm4': {'id': 'm4', 'parentId': 'm3', 'role': 'assistant', 'content': 'hi'},
        }

    async def resolve(_chat_id):
        return 'root-ctx'

    captured = {}

    async def generate_summary(*args, **kwargs):
        captured.update(kwargs)
        return 'summary'

    async def upsert(*args, **kwargs):
        return None

    monkeypatch.setattr(context_compaction, '_load_config', load_config)
    monkeypatch.setattr(context_compaction.Chats, 'get_messages_map_by_chat_id', get_messages)
    monkeypatch.setattr(context_compaction.Chats, 'upsert_message_to_chat_by_id_and_message_id', upsert)
    monkeypatch.setattr(context_compaction, 'resolve_chat_ctx_id', resolve)
    monkeypatch.setattr(context_compaction, '_generate_summary', generate_summary)

    chat = SimpleNamespace(id='chat-1', current_message_id='m4', chat={})
    result = await compact_chat_branch(None, None, chat, 'model-1', {})

    assert result['compacted'] is True
    assert captured['extra_metadata'] == {'chat_id': 'chat-1', 'ctx_id': 'root-ctx'}


@pytest.mark.asyncio
async def test_ensure_ctx_id_resolves_explicit_chat_before_request_metadata(monkeypatch):
    async def resolve(chat_id):
        assert chat_id == 'fork-a'
        return 'fork-ctx'

    monkeypatch.setattr(ctx_id, 'resolve_chat_ctx_id', resolve)
    request = _fake_request(state_metadata={'ctx_id': 'parent-ctx', 'chat_id': 'parent'})
    metadata = {'chat_id': 'fork-a'}

    assert await ensure_ctx_id(request, metadata) == 'fork-ctx'
    assert request.state.metadata['ctx_id'] == 'parent-ctx'


def test_parse_custom_headers_prefers_metadata_chat_id_over_request_state():
    request = _fake_request(ctx_id_value='request-random')
    headers = parse_custom_headers({'X-Context': '{{ctx_id}}'}, metadata={'chat_id': 'chat-a'}, request=request)
    assert headers['X-Context'] == 'chat-a'
