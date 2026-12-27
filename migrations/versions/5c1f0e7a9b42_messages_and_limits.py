"""Rename the message tables, delete chats by cascade, add the limits

``chat_request`` becomes ``messages`` and its misspelled ``promt`` becomes ``prompt``;
the data stays.

Revision ID: 5c1f0e7a9b42
Revises: 76871d871bd8
Create Date: 2026-12-27 19:30:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5c1f0e7a9b42"
down_revision: str | None = "76871d871bd8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.rename_table("chat_request", "messages")
    op.alter_column("messages", "promt", new_column_name="prompt")
    op.execute("ALTER SEQUENCE chat_request_id_seq RENAME TO messages_id_seq")
    op.execute("ALTER TABLE messages RENAME CONSTRAINT pk_chat_request TO pk_messages")
    op.execute("ALTER INDEX ix_chat_request_chat_id RENAME TO ix_messages_chat_id")

    op.rename_table("chat_summary", "chat_summaries")
    op.alter_column("chat_summaries", "last_summarized_id", new_column_name="last_message_id")
    op.execute("ALTER TABLE chat_summaries RENAME CONSTRAINT pk_chat_summary TO pk_chat_summaries")

    op.drop_constraint("fk_chats_user_id_users", "chats", type_="foreignkey")
    op.create_foreign_key("fk_chats_user_id_users", "chats", "users", ["user_id"], ["id"], ondelete="CASCADE")
    op.drop_constraint("fk_chat_request_chat_id_chats", "messages", type_="foreignkey")
    op.create_foreign_key(
        "fk_messages_chat_id_chats", "messages", "chats", ["chat_id"], ["id"], ondelete="CASCADE"
    )
    op.drop_constraint("fk_chat_summary_chat_id_chats", "chat_summaries", type_="foreignkey")
    op.create_foreign_key(
        "fk_chat_summaries_chat_id_chats", "chat_summaries", "chats", ["chat_id"], ["id"], ondelete="CASCADE"
    )

    op.create_table(
        "limit_counters",
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column("used", sa.BigInteger(), nullable=False),
        sa.Column("resets_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key", name="pk_limit_counters"),
    )
    op.create_index("ix_limit_counters_resets_at", "limit_counters", ["resets_at"])
    op.create_table(
        "answer_slots",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("token", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_answer_slots_user_id_users", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name="pk_answer_slots"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("answer_slots")
    op.drop_index("ix_limit_counters_resets_at", table_name="limit_counters")
    op.drop_table("limit_counters")

    op.drop_constraint("fk_chat_summaries_chat_id_chats", "chat_summaries", type_="foreignkey")
    op.drop_constraint("fk_messages_chat_id_chats", "messages", type_="foreignkey")
    op.drop_constraint("fk_chats_user_id_users", "chats", type_="foreignkey")

    op.execute("ALTER TABLE chat_summaries RENAME CONSTRAINT pk_chat_summaries TO pk_chat_summary")
    op.alter_column("chat_summaries", "last_message_id", new_column_name="last_summarized_id")
    op.rename_table("chat_summaries", "chat_summary")

    op.execute("ALTER INDEX ix_messages_chat_id RENAME TO ix_chat_request_chat_id")
    op.execute("ALTER TABLE messages RENAME CONSTRAINT pk_messages TO pk_chat_request")
    op.execute("ALTER SEQUENCE messages_id_seq RENAME TO chat_request_id_seq")
    op.alter_column("messages", "prompt", new_column_name="promt")
    op.rename_table("messages", "chat_request")

    op.create_foreign_key("fk_chats_user_id_users", "chats", "users", ["user_id"], ["id"])
    op.create_foreign_key("fk_chat_request_chat_id_chats", "chat_request", "chats", ["chat_id"], ["id"])
    op.create_foreign_key("fk_chat_summary_chat_id_chats", "chat_summary", "chats", ["chat_id"], ["id"])
