"""Conferência do cadastro pela advogada: confirmar, corrigir, rejeitar, marcar conferido.

A tela fica na etapa 11; aqui estão as regras. Cada decisão vai para a trilha
(ação, contato, quem, quando), sem o valor.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.models import Client, Contact, EvidenceStatus, FieldEvidence
from app.services.classification import audit
from app.services.registration import records
from app.services.registration.extractor import LABELS

TZ = ZoneInfo("America/Sao_Paulo")


class ReviewError(ValueError):
    """Ação recusada. A mensagem é para a advogada (sem dado pessoal)."""


def _client(session: Session, client_id: int) -> tuple[Client, Contact]:
    client = session.get(Client, client_id, with_for_update=True)
    if client is None:
        raise ReviewError("Cadastro não encontrado.")
    contact = session.get(Contact, client.contact_id)
    if contact is None:
        raise ReviewError("Cadastro não encontrado.")
    return client, contact


def _evidence(session: Session, evidence_id: int) -> tuple[FieldEvidence, Client, Contact]:
    ev = session.get(FieldEvidence, evidence_id)
    if ev is None:
        raise ReviewError("Sugestão não encontrada.")
    client, contact = _client(session, ev.client_id)
    session.refresh(ev, with_for_update=True)
    return ev, client, contact


def _confirm(session: Session, ev: FieldEvidence, actor: str, now: datetime) -> None:
    for other in session.scalars(
        select(FieldEvidence).where(
            FieldEvidence.client_id == ev.client_id,
            FieldEvidence.field == ev.field,
            FieldEvidence.status == EvidenceStatus.CONFIRMED,
            FieldEvidence.id != ev.id,
        )
    ).all():
        other.status = EvidenceStatus.REJECTED
        other.note = records.NOTE_REPLACED
        other.decided_at, other.decided_by = now, actor[:64]
    ev.status = EvidenceStatus.CONFIRMED
    ev.decided_at, ev.decided_by = now, actor[:64]


def confirm(session: Session, evidence_id: int, actor: str, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    ev, client, contact = _evidence(session, evidence_id)
    if ev.invalid:
        raise ReviewError("CPF inválido não pode ser confirmado. Use Corrigir.")
    _confirm(session, ev, actor, now)
    records.resolve(session, client)
    audit.record(session, "registration_confirmed", contact.id, actor)
    session.commit()


def reject(session: Session, evidence_id: int, actor: str, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    ev, client, contact = _evidence(session, evidence_id)
    ev.status = EvidenceStatus.REJECTED
    ev.decided_at, ev.decided_by = now, actor[:64]
    records.resolve(session, client)
    audit.record(session, "registration_rejected", contact.id, actor)
    session.commit()


def correct(
    session: Session,
    client_id: int,
    field: str,
    value: str,
    actor: str,
    now: datetime | None = None,
) -> None:
    """Valor digitado pela advogada: entra confirmado. Passa pelas mesmas validações."""
    now = now or datetime.now(UTC)
    if field not in LABELS:
        raise ReviewError("Campo desconhecido.")
    client, contact = _client(session, client_id)
    normalized, valid = records.normalize(field, value)
    if normalized is None or not valid:
        raise ReviewError(f"Valor inválido para {LABELS[field]}. Confira e tente de novo.")
    value_hash, manual_hash = records.keys(field, normalized, None)
    same = session.scalars(
        select(FieldEvidence)
        .where(
            FieldEvidence.client_id == client.id,
            FieldEvidence.field == field,
            FieldEvidence.value_hash == value_hash,
        )
        .order_by(FieldEvidence.id)
    ).all()
    # Se a conversa já trazia o mesmo valor, confirma essa sugestão (guarda o trecho).
    ev = next((e for e in same if e.status != EvidenceStatus.REJECTED and not e.invalid), None)
    ev = ev or next((e for e in same if e.excerpt_hash == manual_hash), None)
    if ev is None:
        ev = FieldEvidence(
            client_id=client.id,
            field=field,
            value=normalized,
            value_hash=value_hash,
            excerpt=None,
            excerpt_hash=manual_hash,
            source="manual",
            status=EvidenceStatus.SUGGESTED,
        )
        session.add(ev)
        session.flush()
    ev.invalid = False
    _confirm(session, ev, actor, now)
    records.resolve(session, client)
    audit.record(session, "registration_corrected", contact.id, actor)
    session.commit()


def set_reviewed(
    session: Session, client_id: int, actor: str, reviewed: bool = True, now: datetime | None = None
) -> None:
    now = now or datetime.now(UTC)
    client, contact = _client(session, client_id)
    client.reviewed = reviewed
    client.reviewed_at = now if reviewed else None
    action = "registration_reviewed" if reviewed else "registration_unreviewed"
    audit.record(session, action, contact.id, actor)
    session.commit()


@dataclass(frozen=True)
class Pending:
    evidence_id: int
    field: str
    description: str  # para a tela, sem o valor


def pending(session: Session, client_id: int) -> list[Pending]:
    """Sugestões aguardando a advogada, com a frase da tela."""
    evidences = session.scalars(
        select(FieldEvidence)
        .where(FieldEvidence.client_id == client_id)
        .order_by(FieldEvidence.informed_at, FieldEvidence.id)
    ).all()
    confirmed = {e.field for e in evidences if e.status == EvidenceStatus.CONFIRMED}
    out = []
    for e in evidences:
        if e.status != EvidenceStatus.SUGGESTED:
            continue
        when = f" em {e.informed_at.astimezone(TZ):%d/%m/%Y}" if e.informed_at else ""
        label = LABELS[e.field]
        if e.invalid:
            text = f"CPF inválido informado{when}: não será usado."
        elif e.field in confirmed:
            text = (
                f"O cliente informou novo valor para {label}{when}. O valor confirmado foi mantido."
            )
        else:
            text = f"Sugestão de {label}{when}."
        if e.note:
            text += f" {e.note}"
        out.append(Pending(e.id, e.field, text))
    return out
