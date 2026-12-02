"""importação de conversas exportadas

Nova tabela chat_imports (zip cifrado em espera, associação ao contato e totais).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-02 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUS = ("awaiting_confirmation", "queued", "done", "failed", "cancelled")


def _ts(name: str, nullable: bool = True, default: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.text("now()") if default else None,
    )


def upgrade() -> None:
    op.create_table(
        "chat_imports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("status", sa.Enum(*_STATUS, name="chat_import_status"), nullable=False),
        sa.Column("storage_path", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("authors", sa.Text(), nullable=True),
        sa.Column("contact_author", sa.Text(), nullable=True),
        sa.Column("new_phone", sa.Text(), nullable=True),
        sa.Column("suggestions", sa.String(length=500), nullable=True),
        sa.Column("contact_id", sa.Integer(), nullable=True),
        sa.Column("export_format", sa.String(length=16), nullable=False),
        sa.Column("message_count", sa.Integer(), nullable=False),
        sa.Column("media_count", sa.Integer(), nullable=False),
        _ts("first_at", nullable=False),
        _ts("last_at", nullable=False),
        sa.Column("n_new", sa.Integer(), nullable=True),
        sa.Column("n_duplicate", sa.Integer(), nullable=True),
        sa.Column("n_media", sa.Integer(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        _ts("next_attempt_at"),
        sa.Column("last_error_type", sa.String(length=64), nullable=True),
        _ts("finished_at"),
        _ts("created_at", nullable=False, default=True),
        _ts("updated_at", nullable=False, default=True),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
            name=op.f("fk_chat_imports_contact_id_contacts"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_imports")),
    )
    op.create_index("ix_chat_imports_status_next", "chat_imports", ["status", "next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_chat_imports_status_next", table_name="chat_imports")
    op.drop_table("chat_imports")
    op.execute("DROP TYPE chat_import_status")
