"""cadastro de clientes (etapa 06)

- Novas tabelas clients (cadastro, um por contato) e field_evidences (origem de
  cada valor: mensagem, trecho literal, confiança e status).
- media.registration_read_at: texto lido já passou pela extração do cadastro.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-10 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_KIND = postgresql.ENUM("lead", "client", "former_client", name="client_kind", create_type=False)
_STATUS = postgresql.ENUM(
    "suggested", "confirmed", "rejected", name="evidence_status", create_type=False
)


def upgrade() -> None:
    _KIND.create(op.get_bind(), checkfirst=True)
    _STATUS.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "clients",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("contact_id", sa.Integer(), nullable=False),
        sa.Column("kind", _KIND, nullable=False),
        sa.Column("full_name", sa.Text(), nullable=True),
        sa.Column("cpf", sa.Text(), nullable=True),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column("phone", sa.Text(), nullable=True),
        sa.Column("street", sa.Text(), nullable=True),
        sa.Column("complement", sa.Text(), nullable=True),
        sa.Column("district", sa.Text(), nullable=True),
        sa.Column("city", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=True),
        sa.Column("postal_code", sa.Text(), nullable=True),
        sa.Column("area", sa.String(length=64), nullable=True),
        sa.Column("category", sa.String(length=120), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("next_action", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=64), nullable=True),
        sa.Column("pending_items", sa.Text(), nullable=True),
        sa.Column("first_contact_at", _TS, nullable=True),
        sa.Column("last_conversation_at", _TS, nullable=True),
        sa.Column("reviewed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("reviewed_at", _TS, nullable=True),
        sa.Column("kit_generated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("fee_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("case_number", sa.Text(), nullable=True),
        sa.Column("folder_url", sa.String(length=500), nullable=True),
        sa.Column("data_origin", sa.String(length=64), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("extracted_up_to_message_id", sa.Integer(), server_default="0", nullable=False),
        sa.Column("extract_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("extract_next_attempt_at", _TS, nullable=True),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
            name=op.f("fk_clients_contact_id_contacts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_clients")),
        sa.UniqueConstraint("contact_id", name=op.f("uq_clients_contact_id")),
    )
    op.create_table(
        "field_evidences",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("client_id", sa.Integer(), nullable=False),
        sa.Column("field", sa.String(length=32), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("value_hash", sa.String(length=64), nullable=False),
        sa.Column("excerpt", sa.Text(), nullable=True),
        sa.Column("excerpt_hash", sa.String(length=64), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=True),
        sa.Column("media_id", sa.Integer(), nullable=True),
        sa.Column("informed_at", _TS, nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("status", _STATUS, nullable=False),
        sa.Column("invalid", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("decided_at", _TS, nullable=True),
        sa.Column("decided_by", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(
            ["client_id"],
            ["clients.id"],
            name=op.f("fk_field_evidences_client_id_clients"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name=op.f("fk_field_evidences_message_id_messages"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["media_id"],
            ["media.id"],
            name=op.f("fk_field_evidences_media_id_media"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_field_evidences")),
        sa.UniqueConstraint(
            "client_id", "field", "value_hash", "excerpt_hash", name="uq_field_evidences_key"
        ),
    )
    op.create_index(op.f("ix_field_evidences_client_id"), "field_evidences", ["client_id"])
    op.create_index(op.f("ix_field_evidences_message_id"), "field_evidences", ["message_id"])
    op.add_column("media", sa.Column("registration_read_at", _TS, nullable=True))


def downgrade() -> None:
    op.drop_column("media", "registration_read_at")
    op.drop_index(op.f("ix_field_evidences_message_id"), table_name="field_evidences")
    op.drop_index(op.f("ix_field_evidences_client_id"), table_name="field_evidences")
    op.drop_table("field_evidences")
    op.drop_table("clients")
    _STATUS.drop(op.get_bind(), checkfirst=True)
    _KIND.drop(op.get_bind(), checkfirst=True)
