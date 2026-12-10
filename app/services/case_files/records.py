"""Gravação, expurgo, desfazer e avisos da ficha do caso e do registro diário."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.domain.models import CaseSheet, Contact, DailyLog, Message, SystemAlert
from app.services.case_files.case_sheet import strip_ids
from app.services.case_files.days import local_day
from app.services.chat_import.service import contact_code

PENDING_ALERT = "daily_logs_pending:"


def ensure_sheet(session: Session, contact_id: int) -> CaseSheet:
    sheet = session.scalar(
        select(CaseSheet).where(CaseSheet.contact_id == contact_id).with_for_update()
    )
    if sheet is None:
        session.execute(
            pg_insert(CaseSheet)
            .values(contact_id=contact_id)
            .on_conflict_do_nothing(index_elements=["contact_id"])
        )
        sheet = session.scalar(
            select(CaseSheet).where(CaseSheet.contact_id == contact_id).with_for_update()
        )
    if sheet is None:  # inserida por outra transação e apagada logo em seguida
        raise LookupError("ficha do caso indisponível")
    return sheet


def sheet_content(sheet: CaseSheet | None) -> dict | None:
    return json.loads(sheet.content) if sheet is not None and sheet.content else None


def set_pending_alert(session: Session, contact_id: int, days: int, now: datetime) -> None:
    """Painel: "CLI-0003: N dias antigos ainda sem resumo." (sem nome nem conteúdo)."""
    code = f"{PENDING_ALERT}{contact_id}"
    if days <= 0:
        session.execute(
            update(SystemAlert)
            .where(SystemAlert.code == code, SystemAlert.resolved_at.is_(None))
            .values(resolved_at=now)
        )
        return
    noun = "dia antigo" if days == 1 else "dias antigos"
    message = (
        f"{contact_code(contact_id)}: {days} {noun} ainda sem resumo. "
        "Eles entram nas próximas varreduras, do mais recente para o mais antigo."
    )
    session.execute(
        pg_insert(SystemAlert)
        .values(code=code, kind="case_files", message_pt=message)
        .on_conflict_do_update(
            index_elements=["code"],
            index_where=SystemAlert.resolved_at.is_(None),
            set_={"message_pt": message},
        )
    )


# ---------------------------------------------------------------- expurgo e desfazer


def purge_case_files(session: Session, contact: Contact, now: datetime) -> list[str | None]:
    """Passo de expurgo (PURGE_STEPS): registros diários, ficha e aviso de pendência."""
    session.execute(delete(DailyLog).where(DailyLog.contact_id == contact.id))
    session.execute(delete(CaseSheet).where(CaseSheet.contact_id == contact.id))
    set_pending_alert(session, contact.id, 0, now)
    return []


def has_case_sheet(session: Session, contact: Contact) -> bool:
    """SAFEGUARDS: já existe ficha do caso gerada."""
    return (
        session.scalar(
            select(CaseSheet.id).where(
                CaseSheet.contact_id == contact.id, CaseSheet.generated_at.is_not(None)
            )
        )
        is not None
    )


def undo_case_files(session: Session, contact_id: int, message_ids: list[int]) -> list[str | None]:
    """UNDO_HOOKS: apaga os registros dos dias afetados (refeitos com o que sobrar) e
    tira da ficha as mensagens removidas. Roda antes de as mensagens saírem."""
    if not message_ids:
        return []
    sent = session.scalars(select(Message.sent_at).where(Message.id.in_(message_ids))).all()
    days = {local_day(at) for at in sent}
    if days:
        session.execute(
            delete(DailyLog).where(DailyLog.contact_id == contact_id, DailyLog.day.in_(days))
        )
    sheet = session.scalar(
        select(CaseSheet).where(CaseSheet.contact_id == contact_id).with_for_update()
    )
    if sheet is not None:
        content = sheet_content(sheet)
        if content is not None:
            sheet.content = json.dumps(strip_ids(content, set(message_ids)), ensure_ascii=False)
        sheet.dirty = True
    return []
