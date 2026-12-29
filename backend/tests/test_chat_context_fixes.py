from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
import pytest_asyncio
from open_webui.models.chat_context_archive import ChatContextArchive, write_archive_text
from open_webui.models.chats import Chat, ChatResponse, Chats
from open_webui.models.chat_messages import ChatMessage
from open_webui.models.chat_views import ChatViewState
from open_webui.models.automations import AutomationRun
from open_webui.routers import chats as chats_router
from open_webui.routers.chats import _active_branch_model_id
from open_webui.models import chats as chats_model
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


def _chat(chat_id: str, user_id: str, **overrides) -> Chat:
    values = {
        'id': chat_id,
        'user_id': user_id,
        'title': chat_id,
        'chat': {},
        'created_at': 1,
        'updated_at': 1,
    }
    values.update(overrides)
    return Chat(**values)


def _archive_row(
    entry_id: str,
    chat_id: str,
    user_id: str,
    content: str,
    storage_key: str,
) -> ChatContextArchive:
    return ChatContextArchive(
        id=entry_id,
        ref=f'ctx:{chat_id}:arc:{entry_id}',
        chat_id=chat_id,
        user_id=user_id,
        kind='tool_result',
        summary=content,
        preview=content,
        storage_key=storage_key,
        chars=len(content),
        estimated_tokens=1,
        created_at=1,
    )


@pytest_asyncio.fixture
async def sqlite_sessions(tmp_path, monkeypatch):
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "test.db"}')
    tables = [
        Chat.__table__,
        ChatContextArchive.__table__,
        ChatMessage.__table__,
        ChatViewState.__table__,
        AutomationRun.__table__,
    ]
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync_conn: Chat.__table__.metadata.create_all(sync_conn, tables=tables))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    @asynccontextmanager
    async def session_context(db=None):
        async with factory() as session:
            yield session

    @asynccontextmanager
    async def open_db():
        async with factory() as session:
            yield session

    monkeypatch.setattr(chats_model, 'get_async_db_context', session_context)
    monkeypatch.setattr(chats_model, 'get_async_db', open_db)

    async def noop(*args, **kwargs):
        return None

    async def empty_recipients(*args, **kwargs):
        return set()

    monkeypatch.setattr(chats_model, 'delete_resource_comments', empty_recipients)
    monkeypatch.setattr(chats_model, 'delete_resource_tags', noop)
    monkeypatch.setattr(chats_model, 'emit_changes', noop)
    yield factory
    await engine.dispose()


def test_active_branch_model_id_uses_active_branch_not_storage_order():
    messages = {
        'u1': {'id': 'u1', 'parentId': None, 'role': 'user', 'content': 'old'},
        'a1': {'id': 'a1', 'parentId': 'u1', 'role': 'assistant', 'model': 'm1'},
        'u2': {'id': 'u2', 'parentId': 'u1', 'role': 'user', 'content': 'new'},
        'a2': {'id': 'a2', 'parentId': 'u2', 'role': 'assistant', 'model': 'm2'},
    }
    chat = SimpleNamespace(current_message_id='a1')
    data = {'history': {'currentId': 'a1', 'messages': messages}, 'models': ['default']}

    assert _active_branch_model_id(chat, data) == 'm1'
    assert _active_branch_model_id(SimpleNamespace(current_message_id=None), {'models': ['fallback']}) == 'fallback'


@pytest.mark.asyncio
async def test_fork_from_shared_snapshot_inherits_source_chat_ctx_id(monkeypatch):
    snapshot = ChatResponse(
        id='share-1',
        user_id='owner',
        title='Shared chat',
        chat={
            'history': {
                'messages': {
                    'u1': {'id': 'u1', 'parentId': None, 'role': 'user', 'content': 'hello'},
                    'a1': {'id': 'a1', 'parentId': 'u1', 'role': 'assistant', 'content': 'hi', 'model': 'm1'},
                },
                'currentId': 'a1',
            }
        },
        updated_at=1,
        created_at=1,
        archived=False,
        share_id='share-1',
        current_message_id='a1',
    )

    async def noop(*args, **kwargs):
        return None

    async def get_accessible_chat(*args, **kwargs):
        return None

    async def get_shared_chat(*args, **kwargs):
        return snapshot

    async def get_shared_model(share_id, db=None):
        return SimpleNamespace(chat_id='source-chat') if share_id == 'share-1' else None

    async def resolve_ctx(chat_id):
        assert chat_id == 'source-chat'
        return 'root-ctx'

    captured = {}

    async def insert_new_chat(chat_id, user_id, form_data, db=None, internal_meta=None, **kwargs):
        captured['meta'] = internal_meta
        captured['chat'] = form_data.chat
        return SimpleNamespace(id=chat_id, chat=form_data.chat, meta=internal_meta or {})

    async def fake_shared_response(chat, user=None, db=None):
        return {'chat': dict(chat.chat)}

    async def fake_chat_response(chat, db=None):
        return chat

    monkeypatch.setattr(chats_router, 'require_chat_import_permission', noop)
    monkeypatch.setattr(chats_router.Chats, 'get_accessible_chat_by_id', get_accessible_chat)
    monkeypatch.setattr(chats_router, 'get_shared_chat_by_id', get_shared_chat)
    monkeypatch.setattr(chats_router.SharedChats, 'get_by_id', get_shared_model)
    monkeypatch.setattr(chats_router, 'resolve_chat_ctx_id', resolve_ctx)
    monkeypatch.setattr(chats_router.Chats, 'insert_new_chat', insert_new_chat)
    monkeypatch.setattr(chats_router, 'shared_chat_response', fake_shared_response)
    monkeypatch.setattr(chats_router, 'publish_event', noop)
    monkeypatch.setattr(chats_router, 'chat_response', fake_chat_response)

    user = SimpleNamespace(id='reader', role='user', name='Reader')
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    await chats_router.fork_chat_by_id(request, 'share-1', None, user=user, db=None)

    assert captured['meta']['ctx_id'] == 'root-ctx'
    assert captured['meta']['forked_from'] == 'source-chat'
    assert captured['chat']['originalChatId'] == 'source-chat'


@pytest.mark.asyncio
async def test_set_chat_ctx_id_and_folder_meta_updates_preserve_each_other(sqlite_sessions):
    factory = sqlite_sessions
    async with factory() as session:
        session.add(
            _chat(
                'chat-1',
                'user-1',
                folder_id='folder-1',
                meta={'folder_status': 'working', 'folder_status_at': 100},
            )
        )
        await session.commit()

    await Chats.set_chat_ctx_id('chat-1', 'ctx-original')
    await Chats.update_chat_folder_priority_by_id('chat-1', 'folder-1', 'user-1', 'high')
    assert await Chats.update_chat_folder_status_by_id('chat-1', 'folder-1', 'user-1', 'waiting') is True
    await Chats.set_chat_ctx_id('chat-1', 'ctx-replacement')

    async with factory() as session:
        row = await session.get(Chat, 'chat-1')
        assert row.meta['ctx_id'] == 'ctx-original'
        assert row.meta['folder_status'] == 'waiting'
        assert row.meta['folder_priority'] == 'high'
        assert row.meta['folder_status_durations']['working'] >= 0

    assert await Chats.update_chat_folder_status_by_id('chat-1', 'folder-1', 'other', 'idle') is False
    assert await Chats.update_chat_folder_priority_by_id('chat-1', 'wrong-folder', 'user-1', 'low') is False


@pytest.mark.asyncio
async def test_delete_all_user_chats_removes_user_archives_in_shared_and_temporary_chats(
    sqlite_sessions, tmp_path, monkeypatch
):
    from open_webui.models import chat_context_archive as archive_model

    factory = sqlite_sessions
    archive_root = tmp_path / 'archives'
    monkeypatch.setenv('CONTEXT_ARCHIVE_DIR', str(archive_root))

    async def noop(*args, **kwargs):
        return None

    monkeypatch.setattr(chats_model.Chats, 'delete_shared_chats_by_user_id', noop)

    rows = [
        ('owned-1', 'user-1'),
        ('owned-1', 'user-2'),
        ('shared-keep', 'user-1'),
        ('shared-keep', 'user-2'),
        ('shared-empty', 'user-1'),
        ('temporary:session:s1', 'user-1'),
    ]
    archive_entries = []
    for index, (chat_id, user_id) in enumerate(rows):
        entry_id = f'entry-{index}'
        storage_key, _, _ = write_archive_text(chat_id, entry_id, f'content-{index}')
        archive_entries.append((entry_id, chat_id, user_id, f'content-{index}', storage_key))

    async with factory() as session:
        session.add(_chat('owned-1', 'user-1'))
        session.add(_chat('shared-keep', 'user-2'))
        session.add(_chat('shared-empty', 'user-2'))
        session.add_all([_archive_row(*row) for row in archive_entries])
        await session.commit()

    assert await Chats.delete_chats_by_user_id('user-1') is True

    async with factory() as session:
        remaining = (await session.execute(ChatContextArchive.__table__.select())).all()
        assert [(row.chat_id, row.user_id) for row in remaining] == [('shared-keep', 'user-2')]
        assert await session.get(Chat, 'owned-1') is None
        assert await session.get(Chat, 'shared-keep') is not None

    remaining_keys = {row[4] for row in archive_entries if row[1] == 'shared-keep' and row[2] == 'user-2'}
    expected_keys = [key for key in (row[4] for row in archive_entries) if key not in remaining_keys]
    for key in expected_keys:
        assert not (archive_root / key).exists()
    for key in remaining_keys:
        assert (archive_root / key).is_file()
    assert (archive_root / next(iter(remaining_keys))).parent.is_dir()
    assert not (archive_root / archive_model._chat_storage_dir('shared-empty')).exists()
    assert not (archive_root / archive_model._chat_storage_dir('temporary:session:s1')).exists()


@pytest.mark.asyncio
async def test_archive_table_prefix_and_call_id_lookup(sqlite_sessions, monkeypatch, tmp_path):
    from open_webui.models import chat_context_archive as archive_model

    factory = sqlite_sessions
    monkeypatch.setenv('CONTEXT_ARCHIVE_DIR', str(tmp_path / 'context_archive'))

    @asynccontextmanager
    async def db_ctx(db=None):
        if db is not None:
            yield db
            return
        async with factory() as session:
            yield session

    monkeypatch.setattr(archive_model, 'get_async_db_context', db_ctx)

    entry_id = 'abcdef1234567890fedcba98'
    storage_key, _, _ = write_archive_text('chat-legacy', entry_id, 'legacy payload')
    row = _archive_row(entry_id, 'chat-legacy', 'user-1', 'legacy payload', storage_key)
    row.call_id = 'call-legacy-1'
    async with factory() as session:
        session.add(row)
        await session.commit()

    found_prefix = await archive_model.ChatContextArchives.get_by_id_prefix('chat-legacy', 'user-1', entry_id[:12])
    assert found_prefix is not None
    assert found_prefix.ref == f'ctx:chat-legacy:arc:{entry_id}'
    assert await archive_model.ChatContextArchives.get_by_id_prefix('chat-legacy', 'user-2', entry_id[:12]) is None

    by_call = await archive_model.ChatContextArchives.get_by_call_ids('chat-legacy', 'user-1', ['call-legacy-1'])
    assert 'call-legacy-1' in by_call
    assert by_call['call-legacy-1'].id == entry_id
