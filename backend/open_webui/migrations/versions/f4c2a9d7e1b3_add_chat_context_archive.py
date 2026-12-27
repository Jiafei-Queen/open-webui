"""add chat context archive table

Revision ID: f4c2a9d7e1b3
Revises: a8c3e5f2d917
Create Date: 2026-12-27 12:00:00

Stores chat-scoped archived context entries so compacted content stays searchable
and readable on demand without rewriting original messages.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = 'f4c2a9d7e1b3'
down_revision: str | None = 'a8c3e5f2d917'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if 'chat_context_archive' not in tables:
        op.create_table(
            'chat_context_archive',
            sa.Column('id', sa.Text(), primary_key=True, nullable=False),
            sa.Column('ref', sa.Text(), nullable=False),
            sa.Column('chat_id', sa.Text(), nullable=False),
            sa.Column('user_id', sa.Text(), nullable=False),
            sa.Column('message_id', sa.Text(), nullable=True),
            sa.Column('item_id', sa.Text(), nullable=True),
            sa.Column('call_id', sa.Text(), nullable=True),
            sa.Column('kind', sa.Text(), nullable=False),
            sa.Column('title', sa.Text(), nullable=True),
            sa.Column('tool_name', sa.Text(), nullable=True),
            sa.Column('summary', sa.Text(), nullable=True),
            sa.Column('preview', sa.Text(), nullable=True),
            sa.Column('storage_key', sa.Text(), nullable=True),
            sa.Column('chars', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('estimated_tokens', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('line_count', sa.Integer(), nullable=True),
            sa.Column('created_at', sa.BigInteger(), nullable=False),
        )
        op.create_index('ix_chat_context_archive_ref', 'chat_context_archive', ['ref'], unique=True)
        op.create_index('ix_chat_context_archive_chat_id', 'chat_context_archive', ['chat_id'])
        op.create_index('ix_chat_context_archive_user_id', 'chat_context_archive', ['user_id'])
        op.create_index('ix_chat_context_archive_message_id', 'chat_context_archive', ['message_id'])
        op.create_index('ix_chat_context_archive_kind', 'chat_context_archive', ['kind'])
        op.create_index('chat_context_archive_chat_message_idx', 'chat_context_archive', ['chat_id', 'message_id'])
        op.create_index('chat_context_archive_chat_kind_idx', 'chat_context_archive', ['chat_id', 'kind'])
        op.create_index('chat_context_archive_chat_created_idx', 'chat_context_archive', ['chat_id', 'created_at'])


def downgrade() -> None:
    op.drop_index('chat_context_archive_chat_created_idx', table_name='chat_context_archive')
    op.drop_index('chat_context_archive_chat_kind_idx', table_name='chat_context_archive')
    op.drop_index('chat_context_archive_chat_message_idx', table_name='chat_context_archive')
    op.drop_index('ix_chat_context_archive_kind', table_name='chat_context_archive')
    op.drop_index('ix_chat_context_archive_message_id', table_name='chat_context_archive')
    op.drop_index('ix_chat_context_archive_user_id', table_name='chat_context_archive')
    op.drop_index('ix_chat_context_archive_chat_id', table_name='chat_context_archive')
    op.drop_index('ix_chat_context_archive_ref', table_name='chat_context_archive')
    op.drop_table('chat_context_archive')
