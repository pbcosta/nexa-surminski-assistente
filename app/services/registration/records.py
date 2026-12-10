"""Gravação das sugestões e cálculo do valor vigente de cada campo do cadastro.

Regras (prompt da etapa 06, D47 a D50):
- valor confirmado pela advogada nunca é sobrescrito: um valor novo e diferente vira
  sugestão pendente;
- a mesma sugestão não é gravada duas vezes, e uma rejeitada não volta para o mesmo
  trecho, nem depois de "Desfazer" e reimportar (chave por HMAC de valor e trecho);
- CPF com dígito verificador errado fica como aviso e nunca entra no cadastro;
- nome lido em documento tem preferência sobre o digitado; divergência com o nome da
  agenda fica anotada.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.crypto import hmac_digest
from app.domain.models import (
    Client,
    ClientKind,
    Contact,
    ContactClassification,
    EvidenceStatus,
    FieldEvidence,
    Message,
)
from app.services.registration.extractor import FIELDS, Candidate
from app.services.registration.validation import (
    cpf_status,
    format_phone,
    names_differ,
    normalize_email,
    normalize_free_text,
    normalize_name,
    normalize_postal_code,
    normalize_state,
    plain,
)

DATA_ORIGIN = "Exportação de conversa"  # lista "Origem" do template Excel
NOTE_NAME_DIVERGES = "Nome do documento difere do nome salvo na agenda."
NOTE_REPLACED = "Substituído por outro valor confirmado."
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

_NORMALIZERS = {
    "full_name": normalize_name,
    "email": normalize_email,
    "postal_code": normalize_postal_code,
    "state": normalize_state,
}


def normalize(field: str, value: str) -> tuple[str | None, bool]:
    """(valor no formato do cadastro, válido)."""
    if field == "cpf":
        return cpf_status(value)
    result = _NORMALIZERS.get(field, normalize_free_text)(value)
    return result, result is not None


def keys(field: str, value: str, excerpt: str | None) -> tuple[str, str]:
    return (
        hmac_digest(f"cadastro:{field}:{plain(value)}"),
        hmac_digest(f"cadastro-trecho:{plain(excerpt or '')}"),
    )


def _evidences(session: Session, client_id: int, field: str | None = None) -> list[FieldEvidence]:
    query = select(FieldEvidence).where(FieldEvidence.client_id == client_id)
    if field is not None:
        query = query.where(FieldEvidence.field == field)
    return list(session.scalars(query.order_by(FieldEvidence.id)).all())


def agenda_name(contact: Contact) -> str | None:
    return contact.saved_name or contact.profile_name


def record_candidate(session: Session, client: Client, contact: Contact, cand: Candidate) -> str:
    """Grava uma sugestão. Devolve o resultado (sem conteúdo, para o relatório)."""
    value, valid = normalize(cand.field, cand.value)
    if value is None:
        return "discarded"
    value_hash, excerpt_hash = keys(cand.field, value, cand.excerpt)
    same_value = [
        e for e in _evidences(session, client.id, cand.field) if e.value_hash == value_hash
    ]
    rejected = [e for e in same_value if e.status == EvidenceStatus.REJECTED]
    if any(e.excerpt_hash == excerpt_hash for e in rejected):
        return "rejected_before"
    if any(e.status != EvidenceStatus.REJECTED for e in same_value):
        return "duplicate"
    note = None
    if (
        cand.field == "full_name"
        and cand.unit.source == "document"
        and names_differ(value, agenda_name(contact))
    ):
        note = NOTE_NAME_DIVERGES
    session.add(
        FieldEvidence(
            client_id=client.id,
            field=cand.field,
            value=value,
            value_hash=value_hash,
            excerpt=cand.excerpt,
            excerpt_hash=excerpt_hash,
            message_id=cand.unit.message_id,
            media_id=cand.unit.media_id,
            informed_at=cand.unit.sent_at,
            source=cand.unit.source,
            confidence=cand.confidence,
            status=EvidenceStatus.SUGGESTED,
            invalid=not valid,
            note=note,
        )
    )
    session.flush()
    return "invalid" if not valid else "new"


def _suggestion_rank(field: str, ev: FieldEvidence) -> tuple:
    from_document = field == "full_name" and ev.source == "document"
    return (from_document, ev.informed_at or ev.created_at or _EPOCH, ev.id)


def current_value(field: str, evidences: list[FieldEvidence]) -> str | None:
    usable = [e for e in evidences if not e.invalid]
    confirmed = [e for e in usable if e.status == EvidenceStatus.CONFIRMED]
    if confirmed:
        return max(confirmed, key=lambda e: (e.decided_at or _EPOCH, e.id)).value
    suggested = [e for e in usable if e.status == EvidenceStatus.SUGGESTED]
    if suggested:
        return max(suggested, key=lambda e: _suggestion_rank(field, e)).value
    return None


def resolve(session: Session, client: Client) -> None:
    """Recalcula os campos do cadastro a partir das evidências."""
    session.flush()
    evidences = _evidences(session, client.id)
    for field in FIELDS.values():
        setattr(client, field, current_value(field, [e for e in evidences if e.field == field]))


def sync(session: Session, client: Client, contact: Contact) -> None:
    """Tipo, telefone (D29), datas da conversa e campos vigentes."""
    if client.kind != ClientKind.FORMER_CLIENT:
        if contact.classification == ContactClassification.CLIENT:
            client.kind = ClientKind.CLIENT
        elif contact.classification == ContactClassification.LEAD:
            client.kind = ClientKind.LEAD
    client.phone = format_phone(contact.phone)
    first, last = session.execute(
        select(func.min(Message.sent_at), func.max(Message.sent_at)).where(
            Message.contact_id == contact.id, Message.deleted_at.is_(None)
        )
    ).one()
    client.first_contact_at, client.last_conversation_at = first, last
    resolve(session, client)


def ensure_client(session: Session, contact: Contact) -> Client:
    client = session.scalar(select(Client).where(Client.contact_id == contact.id))
    if client is None:
        kind = (
            ClientKind.CLIENT
            if contact.classification == ContactClassification.CLIENT
            else ClientKind.LEAD
        )
        # Todo cliente novo nasce sem conferência.
        client = Client(contact_id=contact.id, kind=kind, reviewed=False, data_origin=DATA_ORIGIN)
        session.add(client)
        session.flush()
    return client


# ---------------------------------------------------------------- expurgo e desfazer


def purge_registration(session: Session, contact: Contact, now: datetime) -> list[str | None]:
    """Passo de expurgo (PURGE_STEPS): apaga cadastro e evidências do contato."""
    own = select(Client.id).where(Client.contact_id == contact.id)
    session.execute(delete(FieldEvidence).where(FieldEvidence.client_id.in_(own)))
    session.execute(delete(Client).where(Client.contact_id == contact.id))
    return []


def has_confirmed_registration(session: Session, contact: Contact) -> bool:
    """SAFEGUARDS: cadastro conferido ou com algum campo confirmado."""
    client = session.scalar(select(Client).where(Client.contact_id == contact.id))
    if client is None:
        return False
    if client.reviewed:
        return True
    return (
        session.scalar(
            select(func.count(FieldEvidence.id)).where(
                FieldEvidence.client_id == client.id,
                FieldEvidence.status == EvidenceStatus.CONFIRMED,
            )
        )
        or 0
    ) > 0


def undo_registration(
    session: Session, contact_id: int, message_ids: list[int]
) -> list[str | None]:
    """UNDO_HOOKS: sugestões das mensagens removidas saem. Confirmadas e rejeitadas
    ficam (decisão da advogada; a rejeitada impede a volta), mas sem o trecho."""
    if not message_ids:
        return []
    client = session.scalar(select(Client).where(Client.contact_id == contact_id))
    if client is None:
        return []
    for ev in session.scalars(
        select(FieldEvidence).where(
            FieldEvidence.client_id == client.id, FieldEvidence.message_id.in_(message_ids)
        )
    ).all():
        if ev.status == EvidenceStatus.SUGGESTED:
            session.delete(ev)
        else:
            ev.excerpt = None
            ev.message_id = None
            ev.media_id = None
    resolve(session, client)
    return []
