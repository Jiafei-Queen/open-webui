"""Chat-scoped archive storage for compacted context.

Original chat messages stay untouched. Large or old model-visible content is
copied into a dedicated archive table plus bounded chat-level text files so the
model can search and read it on demand.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

from open_webui.env import DATA_DIR
from open_webui.internal.db import Base, get_async_db_context
from pydantic import BaseModel, ConfigDict
from sqlalchemy import BigInteger, Column, Index, Integer, Text, and_, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


class ChatContextArchive(Base):
    __tablename__ = 'chat_context_archive'

    id = Column(Text, primary_key=True)
    ref = Column(Text, nullable=False, unique=True, index=True)
    chat_id = Column(Text, nullable=False, index=True)
    user_id = Column(Text, nullable=False, index=True)
    message_id = Column(Text, nullable=True, index=True)
    item_id = Column(Text, nullable=True)
    call_id = Column(Text, nullable=True)
    kind = Column(Text, nullable=False, index=True)
    title = Column(Text, nullable=True)
    tool_name = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    preview = Column(Text, nullable=True)
    storage_key = Column(Text, nullable=True)
    chars = Column(Integer, nullable=False, default=0)
    estimated_tokens = Column(Integer, nullable=False, default=0)
    line_count = Column(Integer, nullable=True)
    created_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        Index('chat_context_archive_chat_message_idx', 'chat_id', 'message_id'),
        Index('chat_context_archive_chat_kind_idx', 'chat_id', 'kind'),
        Index('chat_context_archive_chat_created_idx', 'chat_id', 'created_at'),
    )


class ChatContextArchiveModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    ref: str
    chat_id: str
    user_id: str
    message_id: str | None = None
    item_id: str | None = None
    call_id: str | None = None
    kind: str
    title: str | None = None
    tool_name: str | None = None
    summary: str | None = None
    preview: str | None = None
    storage_key: str | None = None
    chars: int = 0
    estimated_tokens: int = 0
    line_count: int | None = None
    created_at: int


# ---------------------------------------------------------------------------
# Chat-level text storage. Files live under DATA_DIR/context_archive/<hash>/.


def get_archive_root() -> Path:
    configured = os.getenv('CONTEXT_ARCHIVE_DIR')
    return Path(configured) if configured else Path(DATA_DIR) / 'context_archive'


def _chat_storage_dir(chat_id: str) -> str:
    return hashlib.sha256(str(chat_id).encode('utf-8', 'replace')).hexdigest()[:24]


def _safe_archive_path(storage_key: str | None) -> Path | None:
    if not storage_key:
        return None
    root = get_archive_root().resolve()
    candidate = (root / storage_key).resolve()
    if root not in candidate.parents and candidate != root:
        return None
    return candidate


def write_archive_text(chat_id: str, entry_id: str, content: str) -> tuple[str, int, int]:
    """Write an immutable archive text file; return (storage_key, chars, line_count)."""
    storable = content or ''
    chat_dir = _chat_storage_dir(chat_id)
    root = get_archive_root()
    directory = root / chat_dir
    directory.mkdir(parents=True, exist_ok=True)
    storage_key = f'{chat_dir}/{entry_id}.txt'
    target = directory / f'{entry_id}.txt'
    temporary = directory / f'.{entry_id}.{os.getpid()}.tmp'
    temporary.write_text(storable, encoding='utf-8')
    temporary.replace(target)
    line_count = _count_lines(storable)
    return storage_key, len(storable), line_count


def _count_lines(content: str) -> int:
    if not content:
        return 0
    return content.count('\n') + (0 if content.endswith('\n') else 1)


def read_archive_file(storage_key: str | None) -> str | None:
    path = _safe_archive_path(storage_key)
    if path is None or not path.is_file():
        return None
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None


def read_archive_line_slice(
    storage_key: str | None,
    start_line: int,
    end_line: int | None,
    max_chars: int,
    start_char: int = 0,
) -> dict[str, Any]:
    """Read a bounded line/character range without loading the full file into memory."""
    path = _safe_archive_path(storage_key)
    if path is None or not path.is_file():
        return {
            'content': '',
            'line_start': start_line,
            'line_end': start_line - 1,
            'truncated': False,
            'next_line': None,
            'next_char': None,
            'missing': True,
        }
    max_chars = max(1, max_chars)
    start_char = max(0, int(start_char or 0))
    parts: list[str] = []
    chars = 0
    last_line = start_line - 1
    truncated = False
    next_line = None
    next_char = None
    with path.open('r', encoding='utf-8', errors='replace') as handle:
        for line_number, raw_line in enumerate(handle, 1):
            if line_number < start_line:
                continue
            if end_line is not None and line_number > end_line:
                truncated = True
                next_line = line_number
                next_char = 0
                break
            line = raw_line.rstrip('\n').rstrip('\r')
            offset = start_char if line_number == start_line else 0
            if offset:
                line = line[offset:]
            addition = line if not parts else f'\n{line}'
            if chars + len(addition) > max_chars:
                if not parts:
                    prefix = addition[:max_chars]
                    parts.append(prefix)
                    chars = len(prefix)
                    last_line = line_number
                    truncated = True
                    next_line = line_number
                    next_char = offset + len(prefix)
                else:
                    truncated = True
                    next_line = line_number
                    next_char = 0
                break
            parts.append(addition)
            chars += len(addition)
            last_line = line_number
    return {
        'content': ''.join(parts),
        'line_start': start_line,
        'line_end': last_line,
        'truncated': truncated,
        'next_line': next_line if truncated else None,
        'next_char': next_char if truncated else None,
        'missing': False,
    }


def _prune_empty_archive_dirs(directory: Path) -> None:
    root = get_archive_root().resolve()
    current = directory
    while current != root and root in current.parents:
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


def delete_archive_storage_keys(storage_keys: list[str]) -> None:
    for key in storage_keys:
        path = _safe_archive_path(key)
        if path and path.is_file():
            try:
                path.unlink()
            except OSError:
                log.warning('Could not remove archive file %s', path)
                continue
            _prune_empty_archive_dirs(path.parent)


def delete_chat_archive_storage(chat_id: str) -> None:
    directory = get_archive_root() / _chat_storage_dir(chat_id)
    if directory.is_dir():
        shutil.rmtree(directory, ignore_errors=True)


# ---------------------------------------------------------------------------
# Table operations.


class ChatContextArchiveTable:
    async def get_existing_refs(self, refs: list[str], db: AsyncSession | None = None) -> set[str]:
        if not refs:
            return set()
        async with get_async_db_context(db) as session:
            result = await session.execute(select(ChatContextArchive.ref).where(ChatContextArchive.ref.in_(refs)))
            return set(result.scalars().all())

    async def insert_many(self, entries: list[dict[str, Any]], db: AsyncSession | None = None) -> list[str]:
        """Insert archive rows and return refs confirmed to exist after the commit."""
        if not entries:
            return []
        refs = [entry['ref'] for entry in entries]
        async with get_async_db_context(db) as session:
            try:
                existing = set(
                    (await session.execute(select(ChatContextArchive.ref).where(ChatContextArchive.ref.in_(refs))))
                    .scalars()
                    .all()
                )
                new_entries = [entry for entry in entries if entry['ref'] not in existing]
                if new_entries:
                    session.add_all([ChatContextArchive(**entry) for entry in new_entries])
                    await session.commit()
            except Exception:
                await session.rollback()
                log.exception('Failed to insert context archive entries')
                raise
            return refs

    async def get_by_ref(self, ref: str, db: AsyncSession | None = None) -> ChatContextArchiveModel | None:
        async with get_async_db_context(db) as session:
            result = await session.execute(select(ChatContextArchive).where(ChatContextArchive.ref == ref))
            row = result.scalars().first()
            return ChatContextArchiveModel.model_validate(row) if row else None

    @staticmethod
    def _scope_filters(
        chat_id: str,
        user_id: str,
        message_ids: list[str] | None = None,
    ) -> list[Any]:
        filters: list[Any] = [
            ChatContextArchive.chat_id == chat_id,
            ChatContextArchive.user_id == user_id,
        ]
        if message_ids is not None:
            if message_ids:
                filters.append(
                    (ChatContextArchive.message_id.in_(message_ids)) | ChatContextArchive.message_id.is_(None)
                )
            else:
                filters.append(ChatContextArchive.message_id.is_(None))
        return filters

    async def get_entries(
        self,
        chat_id: str,
        user_id: str,
        *,
        message_ids: list[str] | None = None,
        kinds: list[str] | None = None,
        limit: int | None = None,
        db: AsyncSession | None = None,
    ) -> list[ChatContextArchiveModel]:
        async with get_async_db_context(db) as session:
            stmt = select(ChatContextArchive).where(*self._scope_filters(chat_id, user_id, message_ids))
            if kinds:
                stmt = stmt.where(ChatContextArchive.kind.in_(kinds))
            stmt = stmt.order_by(ChatContextArchive.created_at.desc(), ChatContextArchive.id.desc())
            if limit is not None:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return [ChatContextArchiveModel.model_validate(row) for row in result.scalars().all()]

    async def get_stats(
        self,
        chat_id: str,
        user_id: str,
        *,
        message_ids: list[str] | None = None,
        db: AsyncSession | None = None,
    ) -> dict[str, int]:
        async with get_async_db_context(db) as session:
            result = await session.execute(
                select(
                    func.count(ChatContextArchive.id),
                    func.coalesce(func.sum(ChatContextArchive.chars), 0),
                    func.coalesce(func.sum(ChatContextArchive.estimated_tokens), 0),
                ).where(*self._scope_filters(chat_id, user_id, message_ids))
            )
            count, chars, tokens = result.one()
            return {
                'count': int(count or 0),
                'chars': int(chars or 0),
                'tokens': int(tokens or 0),
            }

    async def delete_by_chat_ids(self, chat_ids: list[str], db: AsyncSession | None = None) -> int:
        if not chat_ids:
            return 0
        async with get_async_db_context(db) as session:
            result = await session.execute(delete(ChatContextArchive).where(ChatContextArchive.chat_id.in_(chat_ids)))
            await session.commit()
            return int(result.rowcount or 0)

    async def delete_by_message_ids(
        self,
        chat_id: str,
        message_ids: list[str],
        db: AsyncSession | None = None,
    ) -> list[str]:
        if not message_ids:
            return []
        async with get_async_db_context(db) as session:
            result = await session.execute(
                select(ChatContextArchive.storage_key).where(
                    and_(
                        ChatContextArchive.chat_id == chat_id,
                        ChatContextArchive.message_id.in_(message_ids),
                    )
                )
            )
            storage_keys = [key for key in result.scalars().all() if key]
            await session.execute(
                delete(ChatContextArchive).where(
                    and_(
                        ChatContextArchive.chat_id == chat_id,
                        ChatContextArchive.message_id.in_(message_ids),
                    )
                )
            )
            await session.commit()
            return storage_keys

    async def delete_expired_temporary(
        self,
        cutoff: int,
        db: AsyncSession | None = None,
    ) -> list[str]:
        temporary_prefixes = ('temporary:', 'local:')
        async with get_async_db_context(db) as session:
            rows = (
                (
                    await session.execute(
                        select(ChatContextArchive.storage_key).where(
                            ChatContextArchive.created_at < cutoff,
                            ChatContextArchive.chat_id.startswith(temporary_prefixes[0])
                            | ChatContextArchive.chat_id.startswith(temporary_prefixes[1]),
                        )
                    )
                )
                .scalars()
                .all()
            )
            await session.execute(
                delete(ChatContextArchive).where(
                    ChatContextArchive.created_at < cutoff,
                    ChatContextArchive.chat_id.startswith(temporary_prefixes[0])
                    | ChatContextArchive.chat_id.startswith(temporary_prefixes[1]),
                )
            )
            await session.commit()
            return [key for key in rows if key]


ChatContextArchives = ChatContextArchiveTable()
