"""Cadeia pós-importação: processa logo o contato que acabou de ser importado (05b, D44).

A importação marca `Contact.pipeline_requested_at`; o worker roda a cadeia só para
esses contatos, logo depois da fila de importação. Ordem:

    classificação (se ainda não houver) → mídia → cadastro → registro diário e ficha
    → indexação → pasta no Drive → planilha

Cada passo é idempotente e reaproveita os jobs da sua etapa. Passos ainda não
construídos ficam como `None` e são ignorados: a etapa que os criar só troca o
`None` pela função. A partir da mídia, só cliente e lead seguem (D20).
A varredura periódica (PROCESS_INTERVAL_MINUTES) continua como rede de segurança.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.models import ChatImport, ChatImportStatus, Contact, ContactClassification, Message
from app.services.llm.client import LLMConfigError
from app.services.media.policy import is_blocked, is_processable

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], Session]
Step = Callable[[SessionFactory, int, datetime], None]


def _text_messages(session: Session, contact_id: int) -> int:
    return (
        session.scalar(
            select(func.count(Message.id)).where(
                Message.contact_id == contact_id,
                Message.text.is_not(None),
                Message.deleted_at.is_(None),
            )
        )
        or 0
    )


def classify_step(factory: SessionFactory, contact_id: int, now: datetime) -> None:
    """Só para contato ainda sem classe. O export traz o histórico de uma vez, então não
    há a espera de "10 min sem mensagem nova" (D33); o mínimo de mensagens continua."""
    from app.services.classification.service import classify_one

    with factory() as session:
        contact = session.get(Contact, contact_id)
        if contact is None or contact.classification != ContactClassification.UNKNOWN:
            return
        if _text_messages(session, contact_id) < get_settings().CLASSIFY_MIN_MESSAGES:
            return  # a varredura periódica decide depois (CLASSIFY_MAX_WAIT_HOURS)
    classify_one(factory, contact_id, now)


def media_step(factory: SessionFactory, contact_id: int, now: datetime) -> None:
    from app.services.media.gating import release_for_contact
    from app.services.media.processor import process_ready

    release_for_contact(factory, contact_id)
    process_ready(factory, now=now, contact_id=contact_id)


def registration_step(factory: SessionFactory, contact_id: int, now: datetime) -> None:
    from app.services.registration.service import extract_for_contact

    extract_for_contact(factory, contact_id, now)


def case_files_step(factory: SessionFactory, contact_id: int, now: datetime) -> None:
    from app.services.case_files.service import pipeline_step

    pipeline_step(factory, contact_id, now)


# (nome, função). As etapas seguintes trocam o None pela função do seu job.
PRE_GATE_STEPS: list[tuple[str, Step | None]] = [("classification", classify_step)]
POST_IMPORT_STEPS: list[tuple[str, Step | None]] = [
    ("media", media_step),
    ("registration", registration_step),  # etapa 06: cadastro (nome, CPF, e-mail, endereço)
    ("daily_log_and_case_sheet", case_files_step),  # etapa 07: registro diário e ficha
    ("index", None),  # etapa 08: trechos para a busca
    ("drive_folder", None),  # etapa 09
    ("spreadsheet", None),  # etapa 09
]


@dataclass
class PipelineReport:
    contacts: int = 0
    steps: int = 0
    failed: int = 0


def request(session: Session, contact_id: int, now: datetime) -> None:
    session.execute(
        update(Contact).where(Contact.id == contact_id).values(pipeline_requested_at=now)
    )


def _gate(factory: SessionFactory, contact_id: int) -> bool:
    with factory() as session:
        contact = session.get(Contact, contact_id)
        return contact is not None and not is_blocked(contact) and is_processable(contact)


def run_for_contact(
    factory: SessionFactory, contact_id: int, now: datetime, report: PipelineReport
) -> None:
    steps = list(PRE_GATE_STEPS)
    for name, step in steps:
        _run_step(factory, contact_id, now, report, name, step)
    if _gate(factory, contact_id):
        for name, step in POST_IMPORT_STEPS:
            _run_step(factory, contact_id, now, report, name, step)


def _run_step(
    factory: SessionFactory,
    contact_id: int,
    now: datetime,
    report: PipelineReport,
    name: str,
    step: Step | None,
) -> None:
    if step is None:
        return
    try:
        step(factory, contact_id, now)
        report.steps += 1
    except LLMConfigError:
        report.failed += 1
        logger.error("cadeia: chave de API ausente", extra={"contact_id": contact_id, "step": name})
    except Exception as exc:
        report.failed += 1
        logger.error(
            "cadeia: passo falhou; a varredura periódica tenta de novo",
            extra={"contact_id": contact_id, "step": name, "error_type": type(exc).__name__},
        )


def _finish(factory: SessionFactory, contact_id: int, requested: datetime, now: datetime) -> None:
    with factory() as session:
        # Só limpa se ninguém pediu de novo enquanto a cadeia rodava.
        session.execute(
            update(Contact)
            .where(Contact.id == contact_id, Contact.pipeline_requested_at == requested)
            .values(pipeline_requested_at=None)
        )
        session.execute(
            update(ChatImport)
            .where(
                ChatImport.contact_id == contact_id,
                ChatImport.status == ChatImportStatus.DONE,
                ChatImport.processed_at.is_(None),
                ChatImport.finished_at <= requested,
            )
            .values(processed_at=now)
        )
        session.commit()


def run_requested(
    factory: SessionFactory, now: datetime | None = None, limit: int = 20
) -> PipelineReport:
    now = now or datetime.now(UTC)
    report = PipelineReport()
    with factory() as session:
        pending = session.execute(
            select(Contact.id, Contact.pipeline_requested_at)
            .where(Contact.pipeline_requested_at.is_not(None))
            .order_by(Contact.pipeline_requested_at)
            .limit(limit)
        ).all()
    for contact_id, requested in pending:
        run_for_contact(factory, contact_id, now, report)
        _finish(factory, contact_id, requested, now)
        report.contacts += 1
        logger.info("cadeia: contato processado", extra={"contact_id": contact_id})
    return report
