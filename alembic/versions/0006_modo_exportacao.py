"""modo exportação (etapa 05b)

- chat_import_status: novo valor `undone` (importação desfeita).
- chat_imports: canal, token de envio, como foi associada, cobertura anterior,
  fim da cadeia pós-importação e data do "Desfazer".
- contacts: última importação, "conversa lida até" e cadeia pedida.
- messages: importação que criou a mensagem.
- Novas tabelas chat_aliases (só HMAC do título) e upload_tokens (só HMAC do token).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-09 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_STATUS_0005 = ("awaiting_confirmation", "queued", "done", "failed", "cancelled")


def upgrade() -> None:
    op.execute("ALTER TYPE chat_import_status ADD VALUE IF NOT EXISTS 'undone'")

    op.create_table(
        "upload_tokens",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_name", sa.String(length=60), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", _TS, nullable=False),
        sa.Column("last_used_at", _TS, nullable=True),
        sa.Column("revoked_at", _TS, nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_upload_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_upload_tokens_token_hash")),
    )
    op.create_table(
        "chat_aliases",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("contact_id", sa.Integer(), nullable=False),
        sa.Column("alias_hash", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("confirmed_by", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
            name=op.f("fk_chat_aliases_contact_id_contacts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_aliases")),
        sa.UniqueConstraint(
            "contact_id", "alias_hash", "kind", name="uq_chat_aliases_contact_hash"
        ),
    )
    op.create_index(op.f("ix_chat_aliases_alias_hash"), "chat_aliases", ["alias_hash"])

    op.add_column(
        "chat_imports",
        sa.Column("channel", sa.String(length=16), server_default="panel", nullable=False),
    )
    op.add_column("chat_imports", sa.Column("upload_token_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        op.f("fk_chat_imports_upload_token_id_upload_tokens"),
        "chat_imports",
        "upload_tokens",
        ["upload_token_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("chat_imports", sa.Column("associated_by", sa.String(length=16), nullable=True))
    op.add_column("chat_imports", sa.Column("previous_covered_until", _TS, nullable=True))
    op.add_column("chat_imports", sa.Column("processed_at", _TS, nullable=True))
    op.add_column("chat_imports", sa.Column("undone_at", _TS, nullable=True))

    op.add_column("contacts", sa.Column("last_import_at", _TS, nullable=True))
    op.add_column("contacts", sa.Column("covered_until", _TS, nullable=True))
    op.add_column("contacts", sa.Column("pipeline_requested_at", _TS, nullable=True))
    # Cobertura das importações já concluídas.
    op.execute(
        "UPDATE contacts SET "
        "last_import_at = s.finished, covered_until = s.covered FROM ("
        "  SELECT contact_id, max(finished_at) AS finished, max(last_at) AS covered"
        "  FROM chat_imports WHERE status = 'done' AND contact_id IS NOT NULL"
        "  GROUP BY contact_id) s "
        "WHERE contacts.id = s.contact_id"
    )
    # As já concluídas não precisam da cadeia nova: a varredura periódica cobre.
    op.execute("UPDATE chat_imports SET processed_at = finished_at WHERE status = 'done'")

    op.add_column("messages", sa.Column("chat_import_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        op.f("fk_messages_chat_import_id_chat_imports"),
        "messages",
        "chat_imports",
        ["chat_import_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_messages_chat_import_id"), "messages", ["chat_import_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_messages_chat_import_id"), table_name="messages")
    op.drop_constraint(
        op.f("fk_messages_chat_import_id_chat_imports"), "messages", type_="foreignkey"
    )
    op.drop_column("messages", "chat_import_id")
    for col in ("pipeline_requested_at", "covered_until", "last_import_at"):
        op.drop_column("contacts", col)
    op.drop_constraint(
        op.f("fk_chat_imports_upload_token_id_upload_tokens"), "chat_imports", type_="foreignkey"
    )
    for col in (
        "undone_at",
        "processed_at",
        "previous_covered_until",
        "associated_by",
        "upload_token_id",
        "channel",
    ):
        op.drop_column("chat_imports", col)
    op.drop_index(op.f("ix_chat_aliases_alias_hash"), table_name="chat_aliases")
    op.drop_table("chat_aliases")
    op.drop_table("upload_tokens")

    # Desfeita vira cancelada (a versão anterior não conhece `undone`).
    op.execute("UPDATE chat_imports SET status = 'cancelled' WHERE status::text = 'undone'")
    op.execute("ALTER TYPE chat_import_status RENAME TO chat_import_status_old")
    values = ", ".join(f"'{v}'" for v in _STATUS_0005)
    op.execute(f"CREATE TYPE chat_import_status AS ENUM ({values})")
    op.execute(
        "ALTER TABLE chat_imports ALTER COLUMN status TYPE chat_import_status "
        "USING status::text::chat_import_status"
    )
    op.execute("DROP TYPE chat_import_status_old")
