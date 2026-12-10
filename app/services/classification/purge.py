"""Expurgo do conteúdo de contato pessoal (carência vencida) ou excluído.

Depois dele restam: hash do telefone e marcas de bloqueio (para descartar mensagens
futuras) e a auditoria sem conteúdo.

Etapas 06 a 10: toda tabela nova ligada a contatos ou mensagens precisa de um passo em
`PURGE_STEPS` e do nome em `COVERED_TABLES` (um teste falha se faltar). Cadastro
conferido, ficha e kit entram em `SAFEGUARDS` (exigem confirmação extra).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.domain.models import (
    ChatAlias,
    ChatImport,
    ChatImportStatus,
    Contact,
    ContactClassification,
    Media,
    Message,
)
from app.services.case_files.records import has_case_sheet, purge_case_files
from app.services.chat_import import staging
from app.services.chat_import.contacts import phone_variants
from app.services.chat_import.parser import normalize_text
from app.services.chat_import.service import finish
from app.services.classification import audit
from app.services.media.policy import delete_files, is_purge_due, purge_due_sql
from app.services.registration.records import has_confirmed_registration, purge_registration
from app.services.whatsapp.ingest import lock_contact_messages
from app.services.whatsapp.raw_retention import scrub_blocked

logger = logging.getLogger(__name__)

# Passo: apaga no banco e devolve os arquivos a remover DEPOIS do commit.
PurgeStep = Callable[[Session, Contact, datetime], list[str | None]]


def _purge_messages(session: Session, contact: Contact, now: datetime) -> list[str | None]:
    own = select(Message.id).where(Message.contact_id == contact.id)
    # Espera quem estiver usando a mídia (sem skip_locked): nada fica para trás.
    rows = session.scalars(
        select(Media).where(Media.message_id.in_(own)).order_by(Media.id).with_for_update()
    ).all()
    paths = [m.storage_path for m in rows]
    session.execute(delete(Media).where(Media.message_id.in_(own)))
    session.execute(delete(Message).where(Message.contact_id == contact.id))
    return paths


def _cites(item: ChatImport, contact: Contact) -> bool:
    if item.contact_id == contact.id or contact.id in json.loads(item.suggestions or "[]"):
        return True
    phones = set(phone_variants(contact.phone))
    names = {normalize_text(n) for n in (contact.saved_name, contact.profile_name) if n}
    for value in [item.title, item.new_phone, *json.loads(item.authors or "[]")]:
        if value and (phones & set(phone_variants(value)) or normalize_text(value) in names):
            return True
    return False


def _purge_imports(session: Session, contact: Contact, now: datetime) -> list[str | None]:
    open_items = session.scalars(
        select(ChatImport)
        .where(
            ChatImport.status.in_((ChatImportStatus.AWAITING_CONFIRMATION, ChatImportStatus.QUEUED))
        )
        .order_by(ChatImport.id)
        .with_for_update()
    ).all()
    return [finish(i, ChatImportStatus.CANCELLED, now) for i in open_items if _cites(i, contact)]


def _purge_aliases(session: Session, contact: Contact, now: datetime) -> list[str | None]:
    """Sem o alias, uma reexportação do contato expurgado volta a pedir confirmação."""
    session.execute(delete(ChatAlias).where(ChatAlias.contact_id == contact.id))
    return []


PURGE_STEPS: list[PurgeStep] = [
    _purge_imports,
    purge_registration,  # antes das mensagens: as evidências apontam para elas
    purge_case_files,  # registros diários e ficha do caso (etapa 07)
    _purge_messages,
    _purge_aliases,
]
COVERED_TABLES = {
    "messages",
    "media",
    "chat_imports",
    "usage_logs",
    "chat_aliases",
    "clients",
    "field_evidences",
    "daily_logs",
    "case_sheets",
}

# Sinais de "cliente de verdade" além da classe. Etapa 06: cadastro conferido;
# 07: ficha; 10: kit gerado.
SAFEGUARDS: list[Callable[[Session, Contact], bool]] = [
    has_confirmed_registration,
    has_case_sheet,
]


def needs_extra_confirmation(session: Session, contact: Contact) -> bool:
    return contact.ever_client_or_lead or any(check(session, contact) for check in SAFEGUARDS)


def _wipe_identity(contact: Contact, now: datetime) -> None:
    contact.wa_id = None
    contact.phone = None
    contact.profile_name = None
    contact.saved_name = None
    contact.saved_name_removed_at = None
    contact.classification_reason = None
    contact.classification_confidence = None
    contact.classified_up_to_message_id = None
    contact.purge_after = None
    contact.last_import_at = None
    contact.covered_until = None
    contact.pipeline_requested_at = None
    if contact.excluded and contact.classification != ContactClassification.PERSONAL:
        contact.classification = ContactClassification.UNKNOWN
    contact.content_purged_at = now


def purge_contact(
    session_factory: Callable[[], Session], contact_id: int, now: datetime | None = None
) -> bool:
    now = now or datetime.now(UTC)
    # Espera gravações em curso. As seguintes releem o bloqueio e descartam.
    with session_factory() as session:
        lock_contact_messages(session, contact_id)
        session.commit()
    with session_factory() as session:
        contact = session.get(Contact, contact_id, with_for_update=True)
        if contact is None or contact.content_purged_at or not is_purge_due(contact, now):
            session.rollback()
            return False
        paths = [p for step in PURGE_STEPS for p in step(session, contact, now)]
        _wipe_identity(contact, now)
        audit.record(session, "content_purged", contact_id, audit.SYSTEM)
        session.commit()
    media = [p for p in paths if p and not p.startswith("imports/")]
    delete_files(media)
    for path in paths:
        if path and path.startswith("imports/"):
            staging.delete(path)
    logger.info("contato: conteúdo apagado", extra={"contact_id": contact_id})
    return True


def purge_due_contacts(session_factory: Callable[[], Session], now: datetime | None = None) -> int:
    """Varredura idempotente. Um contato com erro não impede os outros."""
    now = now or datetime.now(UTC)
    with session_factory() as session:
        ids = session.scalars(
            select(Contact.id)
            .where(Contact.content_purged_at.is_(None), purge_due_sql(now))
            .order_by(Contact.id)
        ).all()
    if not ids:
        return 0
    # Antes de apagar o wa_id, e fora da transação de cada contato (evita impasse com a fila).
    scrub_blocked(session_factory, now)
    total = 0
    for contact_id in ids:
        try:
            total += purge_contact(session_factory, contact_id, now)
        except Exception as exc:
            logger.error(
                "contato: expurgo falhou; nova tentativa no próximo ciclo",
                extra={"contact_id": contact_id, "error_type": type(exc).__name__},
            )
    return total
