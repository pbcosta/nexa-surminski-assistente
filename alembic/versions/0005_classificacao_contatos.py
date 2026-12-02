"""classificação de contatos

- contact_classification: novos valores `supplier_other` e `uncertain`.
- contacts: origem, confiança e motivo da classificação, carência e expurgo.
- raw_events: payload anulável e first_failed_at.
- Nova tabela audit_logs (sem conteúdo).

A migração não apaga payloads: a primeira varredura do worker aplica o prazo
configurado aos eventos já guardados.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-02 18:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CLASSES_0004 = ("unknown", "client", "lead", "personal")
_SOURCE = sa.Enum("ai", "manual", name="classification_source")
_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.execute("ALTER TYPE contact_classification ADD VALUE IF NOT EXISTS 'supplier_other'")
    op.execute("ALTER TYPE contact_classification ADD VALUE IF NOT EXISTS 'uncertain'")
    _SOURCE.create(op.get_bind())

    op.alter_column("contacts", "wa_id", existing_type=sa.Text(), nullable=True)
    op.add_column("contacts", sa.Column("classification_source", _SOURCE, nullable=True))
    op.add_column("contacts", sa.Column("classification_confidence", sa.Float(), nullable=True))
    op.add_column("contacts", sa.Column("classification_reason", sa.Text(), nullable=True))
    op.add_column("contacts", sa.Column("classified_at", _TS, nullable=True))
    op.add_column("contacts", sa.Column("classified_up_to_message_id", sa.Integer(), nullable=True))
    op.add_column(
        "contacts",
        sa.Column("classify_attempts", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("contacts", sa.Column("classify_next_attempt_at", _TS, nullable=True))
    op.add_column(
        "contacts",
        sa.Column(
            "ever_client_or_lead", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.add_column("contacts", sa.Column("purge_after", _TS, nullable=True))
    op.add_column("contacts", sa.Column("content_purged_at", _TS, nullable=True))
    # Classe que já existia foi decisão humana: a IA não mexe.
    op.execute(
        "UPDATE contacts SET classification_source = 'manual', "
        "ever_client_or_lead = classification::text IN ('client', 'lead'), "
        "classified_up_to_message_id = "
        "(SELECT max(m.id) FROM messages m WHERE m.contact_id = contacts.id) "
        "WHERE classification::text <> 'unknown'"
    )

    op.alter_column("raw_events", "payload", existing_type=sa.Text(), nullable=True)
    op.add_column("raw_events", sa.Column("first_failed_at", _TS, nullable=True))
    op.execute(
        "UPDATE raw_events SET first_failed_at = received_at WHERE NOT processed AND attempts > 0"
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("contact_id", sa.Integer(), nullable=True),
        sa.Column("actor", sa.String(length=64), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_logs")),
    )


def downgrade() -> None:
    # A versão anterior não lê contato sem wa_id e perderia a lista de bloqueio.
    if op.get_bind().execute(sa.text("SELECT 1 FROM contacts WHERE wa_id IS NULL")).first():
        raise RuntimeError(
            "Há contatos apagados (só com hash). Voltar à versão 0004 perderia o bloqueio deles."
        )
    op.drop_table("audit_logs")
    op.execute("DELETE FROM raw_events WHERE payload IS NULL")
    op.drop_column("raw_events", "first_failed_at")
    op.alter_column("raw_events", "payload", existing_type=sa.Text(), nullable=False)

    # Pessoal em carência volta a `unknown`: a versão anterior apagaria a mídia na hora.
    op.execute("UPDATE contacts SET classification = 'unknown' WHERE purge_after IS NOT NULL")
    for col in (
        "content_purged_at",
        "purge_after",
        "ever_client_or_lead",
        "classify_next_attempt_at",
        "classify_attempts",
        "classified_up_to_message_id",
        "classified_at",
        "classification_reason",
        "classification_confidence",
        "classification_source",
    ):
        op.drop_column("contacts", col)
    _SOURCE.drop(op.get_bind())
    op.alter_column("contacts", "wa_id", existing_type=sa.Text(), nullable=False)

    op.execute(
        "UPDATE contacts SET classification = 'unknown' "
        "WHERE classification::text IN ('supplier_other', 'uncertain')"
    )
    op.execute("ALTER TYPE contact_classification RENAME TO contact_classification_old")
    values = ", ".join(f"'{v}'" for v in _CLASSES_0004)
    op.execute(f"CREATE TYPE contact_classification AS ENUM ({values})")
    op.execute("ALTER TABLE contacts ALTER COLUMN classification DROP DEFAULT")
    op.execute(
        "ALTER TABLE contacts ALTER COLUMN classification TYPE contact_classification "
        "USING classification::text::contact_classification"
    )
    op.execute("DROP TYPE contact_classification_old")
