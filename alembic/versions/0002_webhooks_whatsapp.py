"""webhooks do WhatsApp (coexistência)

- RawEvent: provedor e controle de novas tentativas.
- Contact: nome salvo na agenda do app (smb_app_state_sync).
- Message: edição e remoção preservando o registro.
- Media: sha256, legenda, nome do arquivo e status `unavailable`.
- Novas tabelas: history_sync_chunks (progresso) e system_alerts (painel).

Colunas de conteúdo/PII são TEXT contendo tokens Fernet (EncryptedText no ORM).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-01 17:57:45.322570

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MEDIA_STATUS_OLD = ("pending", "downloaded", "processed", "failed", "purged")


def upgrade() -> None:
    op.execute("ALTER TYPE media_status ADD VALUE IF NOT EXISTS 'unavailable'")

    op.create_table(
        "system_alerts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("message_pt", sa.String(length=500), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_system_alerts")),
    )
    op.create_index(
        "uq_system_alerts_open_code",
        "system_alerts",
        ["code"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.create_table(
        "history_sync_chunks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("phase", sa.Integer(), nullable=False),
        sa.Column("chunk_order", sa.Integer(), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("message_count", sa.Integer(), nullable=False),
        sa.Column("raw_event_id", sa.Integer(), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["raw_event_id"],
            ["raw_events.id"],
            name=op.f("fk_history_sync_chunks_raw_event_id_raw_events"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_history_sync_chunks")),
        sa.UniqueConstraint("phase", "chunk_order", name="uq_history_phase_chunk"),
    )
    op.add_column("contacts", sa.Column("saved_name", sa.Text(), nullable=True))
    op.add_column(
        "contacts", sa.Column("saved_name_removed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("media", sa.Column("sha256", sa.String(length=128), nullable=True))
    op.add_column("media", sa.Column("caption", sa.Text(), nullable=True))
    op.add_column("media", sa.Column("filename", sa.Text(), nullable=True))
    op.add_column("messages", sa.Column("original_text", sa.Text(), nullable=True))
    op.add_column("messages", sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("messages", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("raw_events", sa.Column("provider", sa.String(length=32), nullable=True))
    op.add_column(
        "raw_events", sa.Column("attempts", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("raw_events", sa.Column("last_error_type", sa.String(length=64), nullable=True))
    op.add_column(
        "raw_events", sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("raw_events", "next_attempt_at")
    op.drop_column("raw_events", "last_error_type")
    op.drop_column("raw_events", "attempts")
    op.drop_column("raw_events", "provider")
    op.drop_column("messages", "deleted_at")
    op.drop_column("messages", "edited_at")
    op.drop_column("messages", "original_text")
    op.drop_column("media", "filename")
    op.drop_column("media", "caption")
    op.drop_column("media", "sha256")
    op.drop_column("contacts", "saved_name_removed_at")
    op.drop_column("contacts", "saved_name")
    op.drop_table("history_sync_chunks")
    op.drop_index(
        "uq_system_alerts_open_code",
        table_name="system_alerts",
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.drop_table("system_alerts")

    # O Postgres não remove valor de enum: recria o tipo sem `unavailable`.
    op.execute("UPDATE media SET status = 'failed' WHERE status = 'unavailable'")
    op.execute("ALTER TYPE media_status RENAME TO media_status_old")
    values = ", ".join(f"'{v}'" for v in _MEDIA_STATUS_OLD)
    op.execute(f"CREATE TYPE media_status AS ENUM ({values})")
    op.execute("ALTER TABLE media ALTER COLUMN status DROP DEFAULT")
    op.execute(
        "ALTER TABLE media ALTER COLUMN status TYPE media_status USING status::text::media_status"
    )
    op.execute("DROP TYPE media_status_old")
