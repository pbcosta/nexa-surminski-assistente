"""Decisões da advogada no painel. Prevalecem sempre sobre a IA.

Nenhuma exclusão acontece sem a tela de confirmação: `confirm_removal` exige os totais
mostrados nela e, para cliente de verdade, a palavra EXCLUIR.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.crypto import hmac_digest
from app.domain.models import ClassificationSource, Contact, ContactClassification, Message
from app.services.chat_import.contacts import contacts_by_phone, phone_variants
from app.services.classification import audit
from app.services.classification.purge import needs_extra_confirmation
from app.services.classification.service import last_message_id
from app.services.media.policy import is_blocked
from app.services.whatsapp.ingest import lock_contact_messages

CLS = ContactClassification
CONFIRM_WORD = "EXCLUIR"
MANUAL_CLASSES = (CLS.CLIENT, CLS.LEAD, CLS.SUPPLIER_OTHER)
ACTIONS = ("personal", "exclude", "purge_now")


class DecisionRefusedError(ValueError):
    """Recusa com mensagem para a tela (sem conteúdo)."""

    def __init__(self, message_pt: str, status: int = 422) -> None:
        super().__init__(message_pt)
        self.message_pt = message_pt
        self.status = status


@dataclass(frozen=True)
class Summary:
    contact_id: int
    name: str
    phone: str
    total: int
    first_at: datetime | None
    last_at: datetime | None
    last_message_id: int
    needs_extra: bool


def summarize(session: Session, contact: Contact) -> Summary:
    total, first, last, last_id = session.execute(
        select(
            func.count(Message.id),
            func.min(Message.sent_at),
            func.max(Message.sent_at),
            func.max(Message.id),
        ).where(Message.contact_id == contact.id)
    ).one()
    return Summary(
        contact.id,
        contact.saved_name or contact.profile_name or "(sem nome)",
        contact.phone or "(sem telefone)",
        total,
        first,
        last,
        last_id or 0,
        needs_extra_confirmation(session, contact),
    )


def _locked(session: Session, contact_id: int) -> Contact:
    lock_contact_messages(session, contact_id)
    contact = session.get(Contact, contact_id, with_for_update=True, populate_existing=True)
    if contact is None:
        raise DecisionRefusedError("O contato não existe mais.", 404)
    if contact.content_purged_at is not None:
        raise DecisionRefusedError("O conteúdo deste contato já foi apagado.", 409)
    return contact


def mark_manual(session: Session, contact: Contact, cls: ContactClassification) -> None:
    contact.classification = cls
    contact.classification_source = ClassificationSource.MANUAL
    contact.classification_confidence = None
    contact.classification_reason = None
    contact.classified_at = datetime.now(UTC)
    contact.classified_up_to_message_id = last_message_id(session, contact.id)
    contact.classify_attempts = 0
    contact.classify_next_attempt_at = None
    contact.purge_after = None


def change_class(session: Session, contact_id: int, value: str, actor: str) -> None:
    if value not in MANUAL_CLASSES:
        raise DecisionRefusedError("Escolha cliente, lead ou fornecedor/outro.")
    contact = _locked(session, contact_id)
    if is_blocked(contact):
        raise DecisionRefusedError("O contato está bloqueado. Desfaça a exclusão antes.", 409)
    mark_manual(session, contact, CLS(value))
    audit.record(session, f"class_{value}", contact.id, actor)
    session.commit()


def undo(session: Session, contact_id: int, actor: str) -> None:
    contact = _locked(session, contact_id)
    if contact.excluded or contact.classification != CLS.PERSONAL or contact.purge_after is None:
        raise DecisionRefusedError("Este contato não está em carência.", 409)
    mark_manual(session, contact, CLS.UNCERTAIN)
    audit.record(session, "purge_undone", contact.id, actor)
    session.commit()


def can_apply(contact: Contact, action: str) -> bool:
    if contact.content_purged_at is not None or contact.excluded:
        return False
    in_grace = contact.classification == CLS.PERSONAL and contact.purge_after is not None
    if action == "purge_now":
        return in_grace
    if action == "personal":
        return contact.classification != CLS.PERSONAL
    return action == "exclude"


def confirm_removal(
    session: Session,
    contact_id: int,
    action: str,
    total: int,
    shown_last_id: int,
    word: str | None,
    actor: str,
) -> None:
    """Aplica a decisão confirmada na tela. O bloqueio vale na hora; o expurgo vem em seguida."""
    contact = _locked(session, contact_id)
    if not can_apply(contact, action):
        raise DecisionRefusedError("Esta ação não se aplica mais a este contato.", 409)
    summary = summarize(session, contact)
    if (summary.total, summary.last_message_id) != (total, shown_last_id):
        raise DecisionRefusedError(
            "A conversa mudou desde que a tela abriu. Confira os totais de novo.", 409
        )
    if summary.needs_extra and (word or "").strip() != CONFIRM_WORD:
        raise DecisionRefusedError(
            f"Este contato é ou já foi cliente ou lead. Digite {CONFIRM_WORD} para confirmar."
        )
    if action == "exclude":
        contact.excluded = True
        contact.purge_after = None
        _block_hashes(session, phone_variants(contact.phone))
    else:
        mark_manual(session, contact, CLS.PERSONAL)
    audit.record(session, f"removal_{action}", contact.id, actor)
    session.commit()


# ---------------------------------------------------------------- lista de exclusão


def _block_hashes(session: Session, variants: list[str]) -> None:
    """Números sem contato: só o hash, para descartar o que chegar."""
    for number in variants:
        session.execute(
            pg_insert(Contact)
            .values(
                wa_id_hash=hmac_digest(number),
                classification=CLS.UNKNOWN,
                excluded=True,
                classify_attempts=0,
                ever_client_or_lead=False,
                content_purged_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(index_elements=["wa_id_hash"])
        )


def exclude_phone(session: Session, phone: str, actor: str) -> int | None:
    """Número sem contato entra na lista. Se já há contato, devolve o ID para confirmar."""
    variants = phone_variants(phone)
    if not variants:
        raise DecisionRefusedError("Telefone inválido. Use DDD + número.")
    for contact in contacts_by_phone(session, phone):
        if not contact.excluded and contact.content_purged_at is None:
            return contact.id
    _block_hashes(session, variants)
    audit.record(session, "phone_excluded", None, actor)
    session.commit()
    return None


def remove_from_list(session: Session, phone: str, actor: str) -> None:
    """Libera o número: a próxima mensagem cria um contato novo, do zero."""
    if not phone_variants(phone):
        raise DecisionRefusedError("Telefone inválido. Use DDD + número.")
    found = [c for c in contacts_by_phone(session, phone) if is_blocked(c)]
    if not found:
        raise DecisionRefusedError("Este telefone não está bloqueado.", 404)
    for contact in found:
        if contact.content_purged_at is None:
            raise DecisionRefusedError(
                "Este contato está em carência ou a exclusão ainda está em curso.", 409
            )
    for contact in found:
        audit.record(session, "block_removed", contact.id, actor)
        session.delete(contact)
    session.commit()
