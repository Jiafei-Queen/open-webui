import json
from types import SimpleNamespace

import pytest
from open_webui.models.chat_context_archive import ChatContextArchiveModel
from open_webui.tools.builtin import read_chat_archive, search_chat_archive
from open_webui.utils import context_archive
from open_webui.utils import context_compaction
from open_webui.utils.context_archive import (
    archive_text,
    get_archive_stats,
    persist_archive_items,
    read_archive_entry,
    search_archive_entries,
    spill_tool_output,
)
from open_webui.utils.context_projection import SOURCE_MESSAGE_ID_KEY, project_request


class FakeArchiveTable:
    def __init__(self):
        self.rows = {}

    async def get_existing_refs(self, refs, db=None):
        return {ref for ref in refs if ref in self.rows}

    async def insert_many(self, entries, db=None):
        refs = []
        for entry in entries:
            if entry['ref'] not in self.rows:
                self.rows[entry['ref']] = dict(entry)
            refs.append(entry['ref'])
        return refs

    async def get_by_ref(self, ref, db=None):
        row = self.rows.get(ref)
        return ChatContextArchiveModel(**row) if row else None

    def _filter(self, chat_id, user_id, message_ids=None, kinds=None):
        rows = []
        for row in self.rows.values():
            if row['chat_id'] != chat_id or row['user_id'] != user_id:
                continue
            if message_ids is not None:
                if row.get('message_id') is not None and row['message_id'] not in message_ids:
                    continue
            if kinds and row['kind'] not in kinds:
                continue
            rows.append(row)
        rows.sort(key=lambda item: (item['created_at'], item['id']), reverse=True)
        return rows

    async def get_entries(self, chat_id, user_id, *, message_ids=None, kinds=None, limit=None, db=None):
        rows = self._filter(chat_id, user_id, message_ids, kinds)
        if limit is not None:
            rows = rows[:limit]
        return [ChatContextArchiveModel(**row) for row in rows]

    async def get_stats(self, chat_id, user_id, *, message_ids=None, db=None):
        rows = self._filter(chat_id, user_id, message_ids)
        return {
            'count': len(rows),
            'chars': sum(row.get('chars', 0) for row in rows),
            'tokens': sum(row.get('estimated_tokens', 0) for row in rows),
        }

    async def delete_by_chat_ids(self, chat_ids, db=None):
        refs = [ref for ref, row in self.rows.items() if row['chat_id'] in set(chat_ids)]
        for ref in refs:
            self.rows.pop(ref, None)
        return len(refs)

    async def delete_by_message_ids(self, chat_id, message_ids, db=None):
        refs = [
            ref
            for ref, row in self.rows.items()
            if row['chat_id'] == chat_id and row.get('message_id') in set(message_ids)
        ]
        keys = [self.rows[ref].get('storage_key') for ref in refs if self.rows[ref].get('storage_key')]
        for ref in refs:
            self.rows.pop(ref, None)
        return keys

    async def delete_expired_temporary(self, cutoff, db=None):
        refs = [
            ref
            for ref, row in self.rows.items()
            if row['chat_id'].startswith(('temporary:', 'local:')) and row['created_at'] < cutoff
        ]
        keys = [self.rows[ref].get('storage_key') for ref in refs if self.rows[ref].get('storage_key')]
        for ref in refs:
            self.rows.pop(ref, None)
        return keys


@pytest.fixture
def archive_env(monkeypatch, tmp_path):
    fake = FakeArchiveTable()
    monkeypatch.setenv('CONTEXT_ARCHIVE_DIR', str(tmp_path / 'context_archive'))
    monkeypatch.setattr(context_archive, 'ChatContextArchives', fake)
    monkeypatch.setattr(context_archive, '_last_temp_cleanup', 0.0)

    default_map = {
        'm1': {'id': 'm1', 'parentId': None},
        'm2': {'id': 'm2', 'parentId': 'm1'},
    }

    async def default_get_messages_map(_chat_id):
        return default_map

    async def default_get_chat_metadata(_chat_id):
        return SimpleNamespace(
            chat={'history': {'currentId': 'm2', 'messages': default_map}},
            current_message_id='m2',
        )

    monkeypatch.setattr(context_archive.Chats, 'get_messages_map_by_chat_id', default_get_messages_map)
    monkeypatch.setattr(context_archive.Chats, 'get_chat_metadata_by_id', default_get_chat_metadata)
    return fake, tmp_path / 'context_archive'


def test_projection_creates_archive_items_and_compact_stubs_for_old_tool_round():
    messages = [
        {'role': 'system', 'content': 'system prompt', SOURCE_MESSAGE_ID_KEY: 's0'},
        {'role': 'user', 'content': 'first user content', SOURCE_MESSAGE_ID_KEY: 'u1'},
        {
            'role': 'assistant',
            'content': None,
            'reasoning_content': 'r' * 4000,
            'tool_calls': [{'id': 'old-call', 'type': 'function', 'function': {'name': 'run', 'arguments': '{}'}}],
            SOURCE_MESSAGE_ID_KEY: 'a0',
        },
        {'role': 'tool', 'tool_call_id': 'old-call', 'content': 'tool result ' * 2000, SOURCE_MESSAGE_ID_KEY: 'a0'},
        {'role': 'assistant', 'content': 'Visible first reply', SOURCE_MESSAGE_ID_KEY: 'a1'},
        {'role': 'user', 'content': 'second user content', SOURCE_MESSAGE_ID_KEY: 'u2'},
    ]

    result = project_request(
        messages,
        threshold=500,
        user_keep_turns=0,
        archive_chat_id='chat-1',
        archive_user_id='user-1',
    )

    assert result.changed is True
    assert result.after_tokens <= result.threshold
    kinds = {item['kind'] for item in result.archive_items}
    assert {'reasoning', 'tool_result'} <= kinds
    tool_entry = next(item for item in result.archive_items if item['kind'] == 'tool_result')
    assert tool_entry['message_id'] == 'a0'
    assert tool_entry['call_id'] == 'old-call'
    assert tool_entry['tool_name'] == 'run'
    assert 'tool result' in tool_entry['content']
    assistant = next(message for message in result.messages if message['role'] == 'assistant')
    assert tool_entry['ref'] in assistant['content']
    assert '[archived ' in assistant['content']
    assert 'tool_calls' not in assistant
    # Original request objects are not mutated or truncated.
    assert messages[2]['reasoning_content'] == 'r' * 4000
    assert messages[3]['content'] == 'tool result ' * 2000


def test_projection_archives_unprotected_user_turns_and_attachments():
    messages = [
        {'role': 'system', 'content': 'sys'},
        {
            'role': 'user',
            'content': [
                {'type': 'text', 'text': 'old user with big attachment'},
                {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}},
            ],
            'files': [{'id': 'f1', 'name': 'photo.png', 'type': 'image'}],
            SOURCE_MESSAGE_ID_KEY: 'u1',
        },
        {'role': 'user', 'content': 'latest user message', SOURCE_MESSAGE_ID_KEY: 'u2'},
    ]

    result = project_request(
        messages,
        threshold=400,
        user_keep_turns=1,
        archive_chat_id='chat-1',
        archive_user_id='user-1',
    )

    assert result.after_tokens <= result.threshold
    kinds = {item['kind'] for item in result.archive_items}
    assert {'user_message', 'attachment'} <= kinds
    old_user = result.messages[1]
    assert old_user['role'] == 'user'
    assert 'files' not in old_user
    assert '[archived ' in old_user['content']
    assert 'binary' not in old_user
    assert messages[1]['files'][0]['id'] == 'f1'


@pytest.mark.asyncio
async def test_archive_persist_read_page_search_and_spill(archive_env):
    fake, archive_root = archive_env
    content = '\n'.join(f'line {index:03d}: important detail {index}' for index in range(1, 80))
    await persist_archive_items(
        'chat-1',
        'user-1',
        [
            {
                'kind': 'tool_result',
                'content': content,
                'message_id': 'm1',
                'call_id': 'call-1',
                'tool_name': 'run_command',
                'title': 'run_command output',
            }
        ],
    )

    stats = await get_archive_stats('chat-1', 'user-1')
    assert stats['count'] == 1
    assert stats['chars'] == len(content)
    entries = await fake.get_entries('chat-1', 'user-1')
    entry = entries[0]
    assert (archive_root / entry.storage_key).is_file()

    search = await search_archive_entries('chat-1', 'user-1', 'detail 42')
    assert search['total'] == 1
    assert search['matches'][0]['ref'] == entry.ref
    assert any('detail 42' in snippet for snippet in search['matches'][0]['snippets'])

    first_page = await read_archive_entry('chat-1', 'user-1', entry.ref, max_chars=160)
    assert first_page['truncated'] is True
    assert first_page['next_line'] is not None
    assert 'line 001' in first_page['content']
    second_page = await read_archive_entry(
        'chat-1', 'user-1', entry.ref, start_line=first_page['next_line'], max_chars=160
    )
    assert second_page['line_start'] == first_page['next_line']
    assert second_page['content']

    medium_output = 'm' * 20000
    medium_result = await spill_tool_output(
        {'chat_id': 'chat-1', 'user_id': 'user-1', 'message_id': 'm2'},
        'run_command',
        'call-2-medium',
        medium_output,
    )
    assert medium_result.startswith(medium_output)
    assert '[archive ref="arc:' in medium_result
    assert 'lines="1"' in medium_result

    long_output = 'HEAD-START-' + ('x' * 45000) + '-TAIL-END'
    spilled = await spill_tool_output(
        {'chat_id': 'chat-1', 'user_id': 'user-1', 'message_id': 'm2'},
        'run_command',
        'call-2',
        long_output,
    )
    assert len(spilled) < len(long_output)
    assert len(spilled) <= 32000
    assert 'HEAD-START-' in spilled
    assert '-TAIL-END' in spilled
    assert '[archived ref="arc:' in spilled
    assert 'Use read_chat_archive' in spilled
    spilled_entry = next(row for row in fake.rows.values() if row.get('call_id') == 'call-2')
    full_part1 = await read_archive_entry('chat-1', 'user-1', spilled_entry['ref'], offset=0, max_chars=32000)
    full_part2 = await read_archive_entry(
        'chat-1', 'user-1', spilled_entry['ref'], offset=full_part1['next_offset'], max_chars=32000
    )
    assert full_part1['content'] + full_part2['content'] == long_output

    long_line = 'abcdefghij' * 2000
    await persist_archive_items('chat-1', 'user-1', [{'kind': 'reasoning', 'content': long_line, 'message_id': 'm1'}])
    line_entry = next(row for row in fake.rows.values() if row.get('kind') == 'reasoning')
    chunk_one = await read_archive_entry('chat-1', 'user-1', line_entry['ref'], max_chars=500)
    assert chunk_one['truncated'] is True
    assert chunk_one['next_line'] == 1 and chunk_one['next_char'] == 500
    chunk_two = await read_archive_entry(
        'chat-1',
        'user-1',
        line_entry['ref'],
        start_line=chunk_one['next_line'],
        start_char=chunk_one['next_char'],
        max_chars=500,
    )
    assert chunk_two['content'] == long_line[500:1000]


@pytest.mark.asyncio
async def test_archive_search_respects_user_branch_and_cleanup(archive_env, monkeypatch):
    fake, archive_root = archive_env
    await persist_archive_items(
        'chat-1',
        'user-1',
        [
            {'kind': 'assistant_reply', 'content': 'ancestor reply', 'message_id': 'a1'},
            {'kind': 'assistant_reply', 'content': 'other branch reply', 'message_id': 'other'},
        ],
    )
    entries = await fake.get_entries('chat-1', 'user-1')
    ancestor = next(entry for entry in entries if entry.message_id == 'a1')
    other = next(entry for entry in entries if entry.message_id == 'other')
    file_path = archive_root / ancestor.storage_key
    assert file_path.is_file()

    messages_map = {
        'u1': {'id': 'u1', 'parentId': None},
        'a1': {'id': 'a1', 'parentId': 'u1'},
        'u2': {'id': 'u2', 'parentId': 'a1'},
        'a2': {'id': 'a2', 'parentId': 'u2'},
    }

    async def get_messages_map(_chat_id):
        return messages_map

    async def get_chat_metadata(_chat_id):
        return SimpleNamespace(
            chat={'history': {'currentId': 'a2', 'messages': messages_map}},
            current_message_id='a2',
        )

    monkeypatch.setattr(context_archive.Chats, 'get_messages_map_by_chat_id', get_messages_map)
    monkeypatch.setattr(context_archive.Chats, 'get_chat_metadata_by_id', get_chat_metadata)

    metadata = {'message_id': 'a2', 'user_message_id': 'u2'}
    allowed = await read_archive_entry('chat-1', 'user-1', ancestor.ref, metadata=metadata)
    denied = await read_archive_entry('chat-1', 'user-1', other.ref, metadata=metadata)
    assert allowed['content'] == 'ancestor reply'
    assert 'error' in denied

    wrong_user = await search_archive_entries('chat-1', 'user-2', 'ancestor')
    assert wrong_user == {'error': 'Chat archive not found or access denied'} or wrong_user.get('total') == 0
    assert 'error' in await read_archive_entry('chat-1', 'user-2', ancestor.ref)

    deleted = await context_archive.delete_message_archive('chat-1', ['a1'])
    assert deleted is None
    assert not file_path.exists()
    assert ancestor.ref not in fake.rows


@pytest.mark.asyncio
async def test_archive_identity_is_scoped_by_user_for_same_chat_content(archive_env):
    fake, archive_root = archive_env
    item = {
        'kind': 'tool_result',
        'content': 'shared history output',
        'message_id': 'm1',
        'call_id': 'call-1',
        'tool_name': 'run',
    }
    first = await persist_archive_items('chat-1', 'user-1', [item])
    second = await persist_archive_items('chat-1', 'user-2', [item])

    assert first[0]['ref'] != second[0]['ref']
    assert first[0]['id'] != second[0]['id']
    assert len(fake.rows) == 2
    first_path = archive_root / fake.rows[first[0]['ref']]['storage_key']
    second_path = archive_root / fake.rows[second[0]['ref']]['storage_key']
    assert first_path != second_path
    assert first_path.is_file() and second_path.is_file()

    own = await read_archive_entry('chat-1', 'user-2', second[0]['ref'])
    assert own['content'] == 'shared history output'
    denied = await read_archive_entry('chat-1', 'user-1', second[0]['ref'])
    assert 'error' in denied


@pytest.mark.asyncio
async def test_persist_archive_items_returns_nothing_when_file_write_fails(archive_env, monkeypatch):
    fake, _archive_root = archive_env

    def fail_write(*args, **kwargs):
        raise OSError('disk full')

    monkeypatch.setattr(context_archive, 'write_archive_text', fail_write)
    long_output = 'x' * 20000

    assert await archive_text('chat-1', 'user-1', 'tool_result', 'content', call_id='call-1') is None
    spilled = await spill_tool_output(
        {'chat_id': 'chat-1', 'user_id': 'user-1', 'message_id': 'm1'},
        'run',
        'call-1',
        long_output,
    )

    assert spilled == long_output
    assert not fake.rows


@pytest.mark.asyncio
async def test_persist_archive_items_cleans_files_when_insert_fails(archive_env, monkeypatch):
    fake, archive_root = archive_env

    async def fail_insert(*args, **kwargs):
        raise RuntimeError('database unavailable')

    monkeypatch.setattr(fake, 'insert_many', fail_insert)
    long_output = 'y' * 20000

    assert await archive_text('chat-1', 'user-1', 'tool_result', 'content', call_id='call-1') is None
    spilled = await spill_tool_output(
        {'chat_id': 'chat-1', 'user_id': 'user-1', 'message_id': 'm1'},
        'run',
        'call-1',
        long_output,
    )

    assert spilled == long_output
    assert not fake.rows
    assert not list(archive_root.rglob('*.txt'))


@pytest.mark.asyncio
async def test_builtin_archive_tools_report_missing_context(monkeypatch):
    monkeypatch.setattr(context_archive, 'search_archive_entries', search_archive_entries)
    search = await search_chat_archive(query='x', __request__=object(), __user__=None, __chat_id__='chat')
    assert json.loads(search)['error'] == 'User context not available'

    read = await read_chat_archive('ctx:ref', __request__=object(), __user__={'id': 'u1'}, __chat_id__=None)
    assert json.loads(read)['error'] == 'Current chat context not available'


def test_process_messages_with_output_tags_source_message_ids():
    from open_webui.utils.middleware import process_messages_with_output

    processed = process_messages_with_output(
        [
            {'id': 'u1', 'role': 'user', 'content': 'hello'},
            {
                'id': 'a1',
                'role': 'assistant',
                'output': [
                    {'type': 'function_call', 'call_id': 'c1', 'name': 'run', 'arguments': '{}', 'status': 'completed'},
                    {
                        'type': 'function_call_output',
                        'call_id': 'c1',
                        'output': [{'type': 'input_text', 'text': 'done'}],
                        'status': 'completed',
                    },
                ],
            },
        ]
    )
    assert [message[SOURCE_MESSAGE_ID_KEY] for message in processed] == ['u1', 'a1', 'a1']


@pytest.mark.asyncio
async def test_temporary_archives_expire_and_chat_cleanup_removes_files(archive_env):
    fake, archive_root = archive_env
    await persist_archive_items(
        'temporary:session:chat',
        'user-1',
        [{'kind': 'assistant_reply', 'content': 'temporary reply', 'message_id': 't1'}],
    )
    entry = next(row for row in fake.rows.values() if row['chat_id'] == 'temporary:session:chat')
    file_path = archive_root / entry['storage_key']
    assert file_path.is_file()
    entry['created_at'] = 1
    removed = await context_archive.maybe_cleanup_expired_temporary_archives(force=True)
    assert removed == 1
    assert not file_path.exists()
    assert not fake.rows

    await persist_archive_items(
        'chat-delete',
        'user-1',
        [{'kind': 'assistant_reply', 'content': 'delete me', 'message_id': 'd1'}],
    )
    delete_entry = next(row for row in fake.rows.values() if row['chat_id'] == 'chat-delete')
    delete_path = archive_root / delete_entry['storage_key']
    assert delete_path.is_file()
    await context_archive.delete_chat_archive('chat-delete')
    assert not delete_path.exists()
    assert not await fake.get_entries('chat-delete', 'user-1')


@pytest.mark.asyncio
async def test_internal_task_projection_does_not_archive_chat_content(monkeypatch):
    async def load_config():
        return {
            'enable': True,
            'token_threshold': 300,
            'token_cap': 300,
            'user_keep_turns': 0,
            'prompt_template': '',
        }

    async def fail_persist(*args, **kwargs):
        raise AssertionError('internal tasks must not archive into the chat')

    async def fail_stats(*args, **kwargs):
        raise AssertionError('internal tasks must not read chat archive stats')

    monkeypatch.setattr(context_compaction, '_load_config', load_config)
    monkeypatch.setattr(context_compaction, 'persist_archive_items', fail_persist)
    monkeypatch.setattr(context_compaction, 'get_archive_stats', fail_stats)
    payload = {
        'messages': [
            {'role': 'system', 'content': 'task system'},
            {'role': 'user', 'content': 'a' * 1000},
            {'role': 'assistant', 'content': 'b' * 6000},
            {'role': 'user', 'content': 'final task prompt'},
        ]
    }
    result = await context_compaction.apply_task_context_projection(
        payload,
        {'task': 'title', 'chat_id': 'chat-1', 'user_id': 'user-1'},
        None,
    )
    assert result.archive_items == []
    assert result.after_tokens <= result.threshold
    assert '[archived ' not in payload['messages'][2]['content']
    assert 'omitted' in payload['messages'][2]['content'].lower()


def test_legacy_compaction_marker_checkpoint_is_restored():
    from open_webui.utils.context_compaction import _apply_latest_summary_checkpoint

    messages = [
        {'id': 'u1', 'role': 'user', 'content': 'earlier user'},
        {'id': 'a0', 'role': 'assistant', 'content': 'earlier reply'},
        {'id': 'u2', 'role': 'user', 'content': 'new user'},
        {
            'id': 'a1',
            'role': 'assistant',
            'content': 'new reply',
            'output': [
                {'type': 'function_call', 'call_id': 'c1', 'name': 'run', 'arguments': '{}'},
                {'type': 'function_call_output', 'call_id': 'c1', 'output': 'result'},
                {
                    'type': 'open_webui:context_compaction',
                    'call_id': 'c2',
                    'summary': 'legacy checkpoint summary',
                },
                {'type': 'function_call', 'call_id': 'c2', 'name': 'next', 'arguments': '{}'},
            ],
        },
    ]
    retained, summary = _apply_latest_summary_checkpoint(messages, 0)
    assert summary == 'legacy checkpoint summary'
    assert [message['id'] for message in retained] == ['u1', 'u2', 'a1']
    assert all(item.get('type') != 'open_webui:context_compaction' for item in retained[-1]['output'])
    assert [item.get('type') for item in retained[-1]['output']] == ['function_call']


@pytest.mark.asyncio
async def test_archive_tools_exempt_from_spill_and_respect_min_threshold(archive_env):
    fake, _ = archive_env
    huge = 'z' * 50000
    for exempt_tool in ('read_chat_archive', 'search_chat_archive'):
        result = await spill_tool_output(
            {'chat_id': 'chat-1', 'user_id': 'user-1', 'message_id': 'm1'},
            exempt_tool,
            f'call-{exempt_tool}',
            huge,
        )
        assert result == huge
    assert not fake.rows

    tiny = '{"ok": true}'
    tiny_result = await spill_tool_output(
        {'chat_id': 'chat-1', 'user_id': 'user-1', 'message_id': 'm1'},
        'run_command',
        'call-tiny',
        tiny,
    )
    assert tiny_result == tiny
    assert not fake.rows

    medium = 'a' * 800
    medium_result = await spill_tool_output(
        {'chat_id': 'chat-1', 'user_id': 'user-1', 'message_id': 'm1'},
        'run_command',
        'call-medium',
        medium,
    )
    assert medium_result.startswith(medium)
    assert '[archive ref="arc:' in medium_result
    assert len(fake.rows) == 1
    ref = next(iter(fake.rows))
    read_back = await read_archive_entry('chat-1', 'user-1', ref, offset=0, max_chars=2000)
    assert read_back['content'] == medium


@pytest.mark.asyncio
async def test_per_tool_char_limit_override_and_head_tail_truncation(archive_env, monkeypatch):
    fake, _ = archive_env

    async def load_tool_cfg():
        return {
            'tool_max_chars': 32000,
            'tool_min_chars': 500,
            'tool_char_limits': {'web_search': 4000, 'fetch_url': 50000},
        }

    monkeypatch.setattr(context_archive, '_load_tool_archive_config', load_tool_cfg)

    web_out = 'FIRST-RESULT-' + ('w' * 9000) + '-LAST-RESULT'
    spilled_web = await spill_tool_output(
        {'chat_id': 'chat-1', 'user_id': 'user-1', 'message_id': 'm1'},
        'web_search',
        'call-web',
        web_out,
    )
    assert len(spilled_web) <= 4000
    assert 'FIRST-RESULT-' in spilled_web
    assert '-LAST-RESULT' in spilled_web
    assert '[archived ref="arc:' in spilled_web

    fetch_out = 'PAGE-START-' + ('f' * 40000) + '-PAGE-END'
    kept_fetch = await spill_tool_output(
        {'chat_id': 'chat-1', 'user_id': 'user-1', 'message_id': 'm1'},
        'fetch_url',
        'call-fetch',
        fetch_out,
    )
    assert kept_fetch.startswith(fetch_out)
    assert '[archive ref="arc:' in kept_fetch
    assert len(fake.rows) == 2


@pytest.mark.asyncio
async def test_read_archive_char_offset_query_windows_and_single_line_guard(archive_env, monkeypatch):
    fake, _ = archive_env
    single_line = (
        ('intro ' * 500)
        + 'TARGET_ARTIFACTORY_DETAIL_123 '
        + ('middle ' * 1000)
        + 'Artifactory second hit '
        + ('end ' * 500)
    )
    await persist_archive_items(
        'chat-1',
        'user-1',
        [
            {
                'kind': 'tool_result',
                'content': single_line,
                'message_id': 'm1',
                'call_id': 'c1',
                'tool_name': 'fetch_url',
            }
        ],
    )
    ref = next(iter(fake.rows))

    # Out-of-range start_line on single-line text gives explicit hint rather than silent empty content.
    bad_line = await read_archive_entry('chat-1', 'user-1', ref, start_line=10, end_line=200, start_char=2500)
    assert 'error' in bad_line
    assert 'total_lines (1)' in bad_line['error']
    assert 'offset=' in bad_line['error']

    # Character offset slicing works cleanly on single-line text.
    slice_one = await read_archive_entry('chat-1', 'user-1', ref, offset=2500, max_chars=2000)
    assert slice_one['mode'] == 'chars'
    assert slice_one['offset'] == 2500
    assert slice_one['content'] == single_line[2500:4500]
    assert slice_one['next_offset'] == 4500

    # In-entry query jumps directly to matching windows.
    queried = await read_archive_entry('chat-1', 'user-1', ref, query='Artifactory', context_chars=200, max_chars=4000)
    assert queried['mode'] == 'query'
    assert queried['total_matches'] == 2
    assert 'TARGET_ARTIFACTORY_DETAIL_123' in queried['content']
    assert 'Artifactory second hit' in queried['content']
    assert len(queried['matches']) == 2

    # Builtin tool exposes offset and query cleanly.
    raw_tool_json = await read_chat_archive(
        ref=ref,
        query='TARGET_ARTIFACTORY_DETAIL_123',
        context_chars=150,
        __request__=object(),
        __user__={'id': 'user-1'},
        __chat_id__='chat-1',
    )
    parsed = json.loads(raw_tool_json)
    assert parsed['mode'] == 'query'
    assert 'TARGET_ARTIFACTORY_DETAIL_123' in parsed['content']


def test_projection_reuses_existing_tool_archive_ref_without_duplication():
    existing_ref = 'arc:112233445566'
    tool_body = ('detailed fetched content ' * 400) + f'\n\n[archive ref="{existing_ref}" chars="10000" lines="12"]'
    messages = [
        {'role': 'system', 'content': 'system prompt', SOURCE_MESSAGE_ID_KEY: 's0'},
        {'role': 'user', 'content': 'first question', SOURCE_MESSAGE_ID_KEY: 'u1'},
        {
            'role': 'assistant',
            'content': None,
            'tool_calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 'fetch_url', 'arguments': '{}'}}],
            SOURCE_MESSAGE_ID_KEY: 'a1',
        },
        {'role': 'tool', 'tool_call_id': 'c1', 'content': tool_body, SOURCE_MESSAGE_ID_KEY: 'a1'},
        {'role': 'assistant', 'content': 'First answer', SOURCE_MESSAGE_ID_KEY: 'a1'},
        {'role': 'user', 'content': 'follow up question', SOURCE_MESSAGE_ID_KEY: 'u2'},
    ]

    result = project_request(
        messages,
        threshold=400,
        user_keep_turns=0,
        archive_chat_id='chat-1',
        archive_user_id='user-1',
    )

    assert result.changed is True
    assert result.after_tokens <= result.threshold
    assert not any(item['kind'] == 'tool_result' for item in result.archive_items)
    assistant = next(msg for msg in result.messages if msg['role'] == 'assistant')
    assert existing_ref in assistant['content']
    assert 'lines="12"' in assistant['content']


@pytest.mark.asyncio
async def test_compaction_archives_tool_outputs_and_includes_refs_in_summary_prompt(archive_env, monkeypatch):
    fake, _ = archive_env
    captured = {}
    long_tool_text = 'Fetched HF report body: ' + ('Artifactory outage root cause details. ' * 30)

    messages_map = {
        'u1': {'id': 'u1', 'parentId': None, 'role': 'user', 'content': 'Investigate the HF outage'},
        'a1': {
            'id': 'a1',
            'parentId': 'u1',
            'role': 'assistant',
            'content': 'I fetched the report and summarized the root cause.',
            'output': [
                {
                    'type': 'function_call',
                    'call_id': 'call-hf',
                    'name': 'fetch_url',
                    'arguments': '{"url":"https://hf.co"}',
                },
                {
                    'type': 'function_call_output',
                    'call_id': 'call-hf',
                    'output': [{'type': 'input_text', 'text': long_tool_text}],
                },
            ],
        },
    }

    async def load_config():
        return {
            'enable': True,
            'token_threshold': 80000,
            'token_cap': 80000,
            'user_keep_turns': 0,
            'prompt_template': '',
        }

    async def get_messages_map(_chat_id):
        return messages_map

    async def get_chat_metadata(_chat_id):
        return SimpleNamespace(
            chat={'history': {'currentId': 'a1', 'messages': messages_map}},
            current_message_id='a1',
        )

    async def upsert(_chat_id, _msg_id, update, touch=False):
        captured['update'] = update

    async def resolve_ctx(_chat_id):
        return 'ctx-hf'

    async def fake_chat_completion(_request, form_data, user):
        captured['prompt'] = form_data['messages'][0]['content']
        ref = next(iter(fake.rows))
        return {
            'choices': [
                {
                    'message': {
                        'content': (
                            '## Objective\nInvestigate HF outage\n'
                            '## Requirements\nCite exact wording\n'
                            '## Decisions\nUse fetched report\n'
                            '## Work State\nReport fetched\n'
                            '## Next Move\nVerify details\n'
                            '## Relevant Files\n(none)\n'
                            f'## Archived References\n- {ref} (fetch_url): HF outage report\n'
                            '## Important Context\nArtifactory issue'
                        )
                    }
                }
            ]
        }

    async def fake_add_tether(_request, _user, _model_id, models):
        return models

    async def fake_config_many(*_keys):
        return {'system_model.params': {}, 'chat.context_compaction.model': ''}

    monkeypatch.setattr(context_compaction, '_load_config', load_config)
    monkeypatch.setattr(context_compaction, 'ChatContextArchives', fake)
    monkeypatch.setattr(context_compaction, 'persist_archive_items', context_archive.persist_archive_items)
    monkeypatch.setattr(context_compaction.Chats, 'get_messages_map_by_chat_id', get_messages_map)
    monkeypatch.setattr(context_compaction.Chats, 'upsert_message_to_chat_by_id_and_message_id', upsert)
    monkeypatch.setattr(context_compaction, 'resolve_chat_ctx_id', resolve_ctx)
    monkeypatch.setattr(context_compaction.Config, 'get_many', fake_config_many)
    monkeypatch.setattr(context_archive.Chats, 'get_messages_map_by_chat_id', get_messages_map)
    monkeypatch.setattr(context_archive.Chats, 'get_chat_metadata_by_id', get_chat_metadata)

    import open_webui.utils.chat as chat_utils
    import open_webui.utils.models as models_utils

    monkeypatch.setattr(chat_utils, 'generate_chat_completion', fake_chat_completion)
    monkeypatch.setattr(models_utils, 'add_tether_model', fake_add_tether)

    chat = SimpleNamespace(id='chat-1', user_id='user-1', current_message_id='a1', chat={})
    user = SimpleNamespace(id='user-1', name='Tester')
    result = await context_compaction.compact_chat_branch(
        SimpleNamespace(state=SimpleNamespace(metadata={})),
        user,
        chat,
        'model-1',
        {'model-1': {'id': 'model-1', 'info': {'params': {}}}},
    )

    assert result['compacted'] is True
    assert len(fake.rows) == 1
    archived_ref = next(iter(fake.rows))
    assert archived_ref.startswith('arc:')
    assert archived_ref in captured['prompt']
    assert '### Archived References Available:' in captured['prompt']
    assert archived_ref in captured['update']['contextSummary']

    # The archived tool output is readable verbatim after compaction.
    read_back = await read_archive_entry('chat-1', 'user-1', archived_ref, query='Artifactory')
    assert 'Artifactory outage root cause details.' in read_back['content']
