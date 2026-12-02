"""mídia, transcrição e leitura de documentos

- media_status: novos valores `awaiting_classification` e `skipped`.
- Media: hash e tamanho do arquivo, duração, descrição do documento (cifrada),
  controle de tentativas e datas de download e expurgo.
- Nova tabela usage_logs (uso das APIs de IA, sem conteúdo).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-01 21:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MEDIA_STATUS_0002 = ("pending", "downloaded", "processed", "failed", "purged", "unavailable")


def upgrade() -> None:
    op.execute("ALTER TYPE media_status ADD VALUE IF NOT EXISTS 'awaiting_classification'")
    op.execute("ALTER TYPE media_status ADD VALUE IF NOT EXISTS 'skipped'")

    op.add_column("media", sa.Column("doc_description", sa.Text(), nullable=True))
    op.add_column("media", sa.Column("file_sha256", sa.String(length=64), nullable=True))
    op.add_column("media", sa.Column("file_size", sa.Integer(), nullable=True))
    op.add_column("media", sa.Column("duration_seconds", sa.Float(), nullable=True))
    op.add_column("media", sa.Column("downloaded_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("media", sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("media", sa.Column("attempts", sa.Integer(), server_default="0", nullable=False))
    op.add_column("media", sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("media", sa.Column("last_error_type", sa.String(length=64), nullable=True))
    op.create_index("ix_media_status_next", "media", ["status", "next_attempt_at"])

    op.create_table(
        "usage_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("service", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("media_id", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("audio_seconds", sa.Float(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("success", sa.Boolean(), nullable=False),
        sa.Column("error_type", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(
            ["media_id"],
            ["media.id"],
            name=op.f("fk_usage_logs_media_id_media"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usage_logs")),
    )
    op.create_index(op.f("ix_usage_logs_media_id"), "usage_logs", ["media_id"])
    op.create_index("ix_usage_logs_created", "usage_logs", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_usage_logs_created", table_name="usage_logs")
    op.drop_index(op.f("ix_usage_logs_media_id"), table_name="usage_logs")
    op.drop_table("usage_logs")
    op.drop_index("ix_media_status_next", table_name="media")
    for col in (
        "last_error_type",
        "next_attempt_at",
        "attempts",
        "purged_at",
        "downloaded_at",
        "duration_seconds",
        "file_size",
        "file_sha256",
        "doc_description",
    ):
        op.drop_column("media", col)

    # O Postgres não remove valor de enum: recria o tipo sem os valores novos.
    # Aguardando classificação volta a `downloaded`; ignorada vira `processed`.
    op.execute("UPDATE media SET status = 'downloaded' WHERE status = 'awaiting_classification'")
    op.execute("UPDATE media SET status = 'processed' WHERE status = 'skipped'")
    op.execute("ALTER TYPE media_status RENAME TO media_status_old")
    values = ", ".join(f"'{v}'" for v in _MEDIA_STATUS_0002)
    op.execute(f"CREATE TYPE media_status AS ENUM ({values})")
    op.execute("ALTER TABLE media ALTER COLUMN status DROP DEFAULT")
    op.execute(
        "ALTER TABLE media ALTER COLUMN status TYPE media_status USING status::text::media_status"
    )
    op.execute("DROP TYPE media_status_old")
