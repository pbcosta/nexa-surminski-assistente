"""ficha do caso e registro diário (etapa 07)

- daily_logs: um registro por contato e por dia de mensagem.
- case_sheets: ficha do caso, uma por contato (sugestões da IA separadas do status
  definido pela advogada).
- usage_logs: contato e importação atendidos (só IDs), tokens de cache e custo estimado.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-10 14:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "daily_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("contact_id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("topics", sa.Text(), nullable=False),
        sa.Column("documents", sa.Text(), nullable=False),
        sa.Column("pending_items", sa.Text(), nullable=False),
        sa.Column("facts", sa.Text(), nullable=False),
        sa.Column("suggested_status", sa.String(length=64), nullable=True),
        sa.Column("message_count", sa.Integer(), nullable=False),
        sa.Column("audio_count", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("generated_at", _TS, nullable=False),
        sa.Column("sheet_applied", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
            name=op.f("fk_daily_logs_contact_id_contacts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_daily_logs")),
        sa.UniqueConstraint("contact_id", "day", name="uq_daily_logs_contact_day"),
    )
    op.create_table(
        "case_sheets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("contact_id", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("suggested_area", sa.String(length=64), nullable=True),
        sa.Column("suggested_category", sa.String(length=120), nullable=True),
        sa.Column("suggested_status", sa.String(length=64), nullable=True),
        sa.Column("covered_until", _TS, nullable=True),
        sa.Column("generated_at", _TS, nullable=True),
        sa.Column("model", sa.String(length=64), nullable=True),
        sa.Column("scanned_at", _TS, nullable=True),
        sa.Column("scanned_max_message_id", sa.Integer(), server_default="0", nullable=False),
        sa.Column("pending_days", sa.Integer(), server_default="0", nullable=False),
        sa.Column("dirty", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_attempt_at", _TS, nullable=True),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
            name=op.f("fk_case_sheets_contact_id_contacts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_case_sheets")),
        sa.UniqueConstraint("contact_id", name=op.f("uq_case_sheets_contact_id")),
    )

    op.add_column("usage_logs", sa.Column("contact_id", sa.Integer(), nullable=True))
    op.add_column("usage_logs", sa.Column("chat_import_id", sa.Integer(), nullable=True))
    op.add_column("usage_logs", sa.Column("cache_read_tokens", sa.Integer(), nullable=True))
    op.add_column("usage_logs", sa.Column("cache_write_tokens", sa.Integer(), nullable=True))
    op.add_column("usage_logs", sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True))
    op.create_index(op.f("ix_usage_logs_contact_id"), "usage_logs", ["contact_id"])
    op.create_index(op.f("ix_usage_logs_chat_import_id"), "usage_logs", ["chat_import_id"])
    op.create_foreign_key(
        op.f("fk_usage_logs_chat_import_id_chat_imports"),
        "usage_logs",
        "chat_imports",
        ["chat_import_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_usage_logs_chat_import_id_chat_imports"), "usage_logs", type_="foreignkey"
    )
    op.drop_index(op.f("ix_usage_logs_chat_import_id"), table_name="usage_logs")
    op.drop_index(op.f("ix_usage_logs_contact_id"), table_name="usage_logs")
    for column in ("cost_usd", "cache_write_tokens", "cache_read_tokens", "chat_import_id"):
        op.drop_column("usage_logs", column)
    op.drop_column("usage_logs", "contact_id")
    op.drop_table("case_sheets")
    op.drop_table("daily_logs")
