"""Fila de classificação e aplicação das regras (docs/decisoes.md, D33 em diante).

A IA só decide contato `unknown` e só promove `lead` a `client`. Nunca altera decisão
da advogada, nunca rebaixa, e nada abaixo do limiar leva à exclusão: vai para a fila
"Revisar contatos" (`uncertain`).

A chamada de IA acontece sem trava. Ao gravar, o contato é travado e relido: se algo
mudou no meio (classe, exclusão, mensagem nova), o resultado é descartado.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import anthropic
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.models import ClassificationSource, Contact, ContactClassification, Message
from app.services.chat_import.parser import normalize_text
from app.services.classification.classifier import Verdict, classify
from app.services.classification.sample import build_sample, has_text
from app.services.llm.client import LLMConfigError, LLMRefusalError
from app.services.whatsapp.ingest import create_alert, lock_contact_messages
from app.services.whatsapp.raw_retention import scrub_blocked

logger = logging.getLogger(__name__)
CLS = ContactClassification

# Filtro barato: decide se vale perguntar à IA. Sozinho não promove ("assinei" pode
# ser a rescisão trabalhista). Comparado sem acentos e em minúsculas.
CONTRACT_SIGNALS = re.compile(
    r"\bassin(?:ei|ado|ada|amos|ou)\b"
    r"|\bcontrat(?:o|ei|ar|ada|amos)\b"
    r"|\bprocuracao\b"
    r"|\bhonorarios\b"
    r"|\b(?:fiz|mandei|enviei|paguei|segue)\b.{0,40}\b(?:pix|comprovante|entrada|parcela|sinal)\b"
    r"|\bfechad[oa]\b|\bvamos fechar\b"
)


@dataclass
class ClassifyReport:
    classified: int = 0
    personal: int = 0
    review: int = 0
    promoted: int = 0
    unchanged: int = 0
    stale: int = 0
    retried: int = 0
    suspended: int = 0


@dataclass(frozen=True)
class _Snapshot:
    contact_id: int
    classification: ContactClassification
    last_message_id: int


def _plain(value: str) -> str:
    norm = unicodedata.normalize("NFKD", normalize_text(value))
    return "".join(c for c in norm if not unicodedata.combining(c)).lower()


def has_contract_signal(text: str) -> bool:
    return bool(CONTRACT_SIGNALS.search(_plain(text)))


# ---------------------------------------------------------------- fila


def _queue(session: Session, now: datetime, limit: int) -> list[int]:
    s = get_settings()
    last_id, newest, oldest = (
        func.max(Message.id),
        func.max(Message.created_at),
        func.min(Message.created_at),
    )
    n_text = func.count(Message.text).filter(Message.deleted_at.is_(None))
    base = (
        select(Contact.id)
        .join(Message, Message.contact_id == Contact.id)
        .where(
            Contact.excluded.is_(False),
            Contact.content_purged_at.is_(None),
            or_(
                Contact.classify_next_attempt_at.is_(None),
                Contact.classify_next_attempt_at <= now,
            ),
        )
        .group_by(Contact.id)
        .having(newest <= now - timedelta(minutes=s.CLASSIFY_QUIET_MINUTES))
        .order_by(Contact.id)
        .limit(limit)
    )
    new = session.scalars(
        base.where(Contact.classification == CLS.UNKNOWN).having(
            or_(
                n_text >= s.CLASSIFY_MIN_MESSAGES,
                oldest <= now - timedelta(hours=s.CLASSIFY_MAX_WAIT_HOURS),
            )
        )
    ).all()
    leads = session.scalars(
        base.where(Contact.classification == CLS.LEAD).having(
            last_id > func.coalesce(Contact.classified_up_to_message_id, 0)
        )
    ).all()
    return [*new, *leads][:limit]


def last_message_id(session: Session, contact_id: int) -> int:
    return session.scalar(select(func.max(Message.id)).where(Message.contact_id == contact_id)) or 0


# ---------------------------------------------------------------- aplicação


def _locked(session: Session, snap: _Snapshot) -> Contact | None:
    """Contato travado, se nada mudou desde a leitura."""
    lock_contact_messages(session, snap.contact_id)
    contact = session.get(Contact, snap.contact_id, with_for_update=True)
    if (
        contact is None
        or contact.excluded
        or contact.classification != snap.classification
        or last_message_id(session, snap.contact_id) != snap.last_message_id
    ):
        return None
    return contact


def _set(contact: Contact, cls: ContactClassification, snap: _Snapshot, now: datetime) -> None:
    contact.classification = cls
    contact.classification_source = ClassificationSource.AI
    contact.classified_at = now
    _advance(contact, snap)


def _advance(contact: Contact, snap: _Snapshot) -> None:
    contact.classified_up_to_message_id = snap.last_message_id
    contact.classify_attempts = 0
    contact.classify_next_attempt_at = None


def _apply(session: Session, snap: _Snapshot, verdict: Verdict | None, now: datetime) -> str:
    """`verdict=None`: não há o que perguntar à IA (sem texto, recusa, falhas, sem sinal)."""
    s = get_settings()
    contact = _locked(session, snap)
    if contact is None:
        session.rollback()
        return "stale"
    sure = verdict is not None and verdict.confidence >= s.CLASSIFY_MIN_CONFIDENCE
    outcome = "classified"
    if snap.classification == CLS.LEAD:
        if verdict is not None and sure and verdict.classification == CLS.CLIENT:
            _set(contact, CLS.CLIENT, snap, now)
            outcome = "promoted"
        else:
            _advance(contact, snap)
            outcome = "unchanged"
    elif verdict is None or not sure or verdict.classification == CLS.UNCERTAIN:
        _set(contact, CLS.UNCERTAIN, snap, now)
        outcome = "review"
    else:
        _set(contact, verdict.classification, snap, now)
        if verdict.classification == CLS.PERSONAL:
            # Com carência zero, o prazo já vence: o expurgo apaga no ciclo seguinte.
            contact.purge_after = now + timedelta(hours=s.PERSONAL_PURGE_GRACE_HOURS)
            outcome = "personal"
    if outcome != "unchanged":
        contact.classification_confidence = verdict.confidence if verdict else None
        contact.classification_reason = (
            verdict.reason if verdict else "Não foi possível classificar automaticamente."
        )
    session.commit()
    return outcome


def _register_failure(
    session_factory: Callable[[], Session], snap: _Snapshot, exc: Exception, now: datetime
) -> str:
    with session_factory() as session:
        contact = session.get(Contact, snap.contact_id, with_for_update=True)
        if contact is None or contact.classification != snap.classification:
            session.rollback()
            return "stale"
        contact.classify_attempts += 1
        if contact.classify_attempts < get_settings().CLASSIFY_MAX_ATTEMPTS:
            contact.classify_next_attempt_at = now + timedelta(minutes=2**contact.classify_attempts)
            session.commit()
            return "retried"
        create_alert(
            session,
            code=f"classification_failed:{snap.contact_id}",
            kind="technical",
            message_pt="Um contato não pôde ser classificado. Veja a tela Revisar contatos.",
        )
        session.commit()
    logger.warning(
        "classificação: tentativas esgotadas",
        extra={"contact_id": snap.contact_id, "error_type": type(exc).__name__},
    )
    with session_factory() as session:
        return _apply(session, snap, None, now)


def classify_one(
    session_factory: Callable[[], Session],
    contact_id: int,
    now: datetime,
    client: anthropic.Anthropic | None = None,
) -> str:
    with session_factory() as session:
        contact = session.get(Contact, contact_id)
        if contact is None or contact.excluded:
            return "stale"
        messages = session.scalars(
            select(Message)
            .where(Message.contact_id == contact_id)
            .order_by(Message.sent_at, Message.id)
        ).all()
        if not messages:
            return "stale"
        snap = _Snapshot(contact_id, contact.classification, max(m.id for m in messages))
        if snap.classification not in (CLS.UNKNOWN, CLS.LEAD):
            return "stale"
        mark = contact.classified_up_to_message_id or 0
        names = [contact.profile_name, contact.saved_name]
        sample = build_sample(messages, contact.profile_name)
        ask = sample.n_messages > 0
        if snap.classification == CLS.LEAD:
            ask = any(
                m.id > mark and has_text(m) and has_contract_signal(m.text or "") for m in messages
            )
    verdict = None
    if ask:
        try:
            verdict = classify(sample, names, session_factory, client)
        except LLMConfigError:
            raise
        except LLMRefusalError:
            verdict = None  # recusa não muda numa nova tentativa
        except Exception as exc:
            return _register_failure(session_factory, snap, exc, now)
    with session_factory() as session:
        return _apply(session, snap, verdict, now)


def classify_pending(
    session_factory: Callable[[], Session],
    now: datetime | None = None,
    client: anthropic.Anthropic | None = None,
) -> ClassifyReport:
    now = now or datetime.now(UTC)
    report = ClassifyReport()
    with session_factory() as session:
        ids = _queue(session, now, get_settings().CLASSIFY_BATCH)
    for contact_id in ids:
        try:
            outcome = classify_one(session_factory, contact_id, now, client)
        except LLMConfigError:
            logger.error("classificação suspensa: chave de API ausente")
            report.suspended = 1
            break
        setattr(report, outcome, getattr(report, outcome) + 1)
        logger.info("classificação", extra={"contact_id": contact_id, "outcome": outcome})
    if report.personal:
        scrub_blocked(session_factory, now)
    return report
