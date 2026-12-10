"""Registro diário e ficha do caso (etapa 07, D53 a D58).

Roda logo após cada importação (passo `daily_log_and_case_sheet` da cadeia, 05b) e na
varredura periódica, só para contatos visíveis (`visible_contact()`: cliente ou lead).

Por contato e por rodada:
1. Acha os dias de mensagem novos ou mudados e prontos (`days.overview`).
2. Agrupa dias curtos (D55). Se tudo cabe no teto `IMPORT_MAX_LLM_CALLS` (com uma
   chamada reservada à ficha), gera do mais antigo para o mais recente. Se não cabe,
   gera os mais recentes que couberem; as varreduras seguintes continuam para trás
   (decisão da usuária, D56).
3. Atualiza a ficha com os registros novos (MODEL_SMART).
4. Antes de cada chamada, confere o teto diário global (`budget.allows`): atingido, a
   rodada para e o resto espera o dia seguinte.
5. No fim, guarda quantos dias faltam ("N dias antigos ainda sem resumo") e dispara os
   ganchos depois da ficha (`AFTER_SHEET_HOOKS`: pasta no Drive, etapa 09).

A IA é chamada sem trava. Ao gravar, o contato é travado e relido; se deixou de ser
visível, ou se o dia mudou enquanto a IA respondia, nada é gravado.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import anthropic
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.models import (
    CaseSheet,
    ChatImport,
    ChatImportStatus,
    Client,
    Contact,
    ContactClassification,
    DailyLog,
    Media,
    Message,
)
from app.services.case_files import budget, case_sheet, daily_log, records
from app.services.case_files.days import (
    DayInfo,
    DayText,
    load_texts,
    local_day,
    overview,
    plan_groups,
)
from app.services.llm.client import LLMConfigError
from app.services.media.policy import is_processable, visible_contact
from app.services.registration import records as registration
from app.services.whatsapp.ingest import create_alert, lock_contact_messages

logger = logging.getLogger(__name__)
SessionFactory = Callable[[], Session]
AfterSheetHook = Callable[[SessionFactory, int, datetime], None]

# Etapa 09: a pasta do cliente no Drive publica o resumo atualizado. Só a varredura
# chama estes ganchos; na cadeia pós-importação o passo `drive_folder` já vem depois.
AFTER_SHEET_HOOKS: list[AfterSheetHook] = []

# Status do template que encerram o caso (fora de "Conversas desatualizadas").
INACTIVE_STATUSES = ("8. Concluído", "9. Não fechou")


@dataclass
class CaseFilesReport:
    contacts: int = 0
    calls: int = 0
    logs: int = 0
    regrouped_days: int = 0
    sheets: int = 0
    pending_days: int = 0
    paused: bool = False
    failed: int = 0


class _Stop(Exception):
    """Fim da rodada deste contato (teto de chamadas, teto diário ou contato saiu)."""


@dataclass
class _Run:
    factory: SessionFactory
    contact_id: int
    kind: str
    chat_import_id: int | None
    now: datetime
    client: anthropic.Anthropic | None
    report: CaseFilesReport
    calls: int = 0

    def spend(self) -> None:
        """Antes de cada chamada: teto por rodada e teto diário global."""
        if self.calls >= get_settings().IMPORT_MAX_LLM_CALLS:
            raise _Stop
        if not budget.allows(self.factory, self.now):
            self.report.paused = True
            raise _Stop
        self.calls += 1
        self.report.calls += 1


# ---------------------------------------------------------------- leitura e gravação


def _locked_visible(session: Session, contact_id: int) -> Contact | None:
    lock_contact_messages(session, contact_id)
    contact = session.get(Contact, contact_id, with_for_update=True)
    if contact is None or contact.content_purged_at or not is_processable(contact):
        return None
    return contact


def _kind(contact: Contact) -> str:
    return "cliente" if contact.classification == ContactClassification.CLIENT else "lead"


def _dirty(session: Session, contact_id: int) -> tuple[dict[date, DayInfo], list[DayInfo]]:
    days = overview(session, contact_id)
    stored = dict(
        session.execute(
            select(DailyLog.day, DailyLog.fingerprint).where(DailyLog.contact_id == contact_id)
        ).all()
    )
    gone = [d for d in stored if d not in days]  # dia sem mensagens (ex.: "Desfazer")
    if gone:
        session.query(DailyLog).filter(
            DailyLog.contact_id == contact_id, DailyLog.day.in_(gone)
        ).delete(synchronize_session=False)
    return days, [d for d in days.values() if stored.get(d.day) != d.fingerprint]


def _save_logs(run: _Run, group: list[DayText], results: dict, model: str) -> int:
    with run.factory() as session:
        if _locked_visible(session, run.contact_id) is None:
            session.rollback()
            raise _Stop
        current = overview(session, run.contact_id)
        saved = 0
        for day in group:
            result = results.get(day.day)
            now_info = current.get(day.day)
            if result is None or now_info is None or now_info.fingerprint != day.info.fingerprint:
                continue  # o dia mudou enquanto a IA respondia: refeito na próxima rodada
            values = {
                **daily_log.as_columns(result),
                "message_count": day.info.message_count,
                "audio_count": day.info.audio_count,
                "fingerprint": day.info.fingerprint,
                "model": model[:64],
                "generated_at": run.now,
                "sheet_applied": False,
            }
            log = session.scalar(
                select(DailyLog).where(
                    DailyLog.contact_id == run.contact_id, DailyLog.day == day.day
                )
            )
            if log is None:
                session.add(DailyLog(contact_id=run.contact_id, day=day.day, **values))
            else:
                for key, value in values.items():
                    setattr(log, key, value)
            saved += 1
        session.commit()
    run.report.logs += saved
    return saved


def _failure(run: _Run, exc: Exception) -> None:
    with run.factory() as session:
        sheet = records.ensure_sheet(session, run.contact_id)
        sheet.attempts += 1
        exhausted = sheet.attempts >= get_settings().CASE_FILES_MAX_ATTEMPTS
        if exhausted:
            sheet.attempts = 0
            sheet.next_attempt_at = None
            create_alert(
                session,
                code=f"case_files_failed:{run.contact_id}",
                kind="technical",
                message_pt=(
                    "Não foi possível resumir parte de uma conversa. O sistema tenta de "
                    "novo na próxima varredura."
                ),
            )
        else:
            sheet.next_attempt_at = run.now + timedelta(minutes=2**sheet.attempts)
        session.commit()
    run.report.failed += 1
    logger.warning(
        "ficha/registro: falha na IA",
        extra={
            "contact_id": run.contact_id,
            "error_type": type(exc).__name__,
            "exhausted": exhausted,
        },
    )


def _call_group(run: _Run, group: list[DayText]) -> None:
    run.spend()
    try:
        outcome, model = daily_log.generate(
            group,
            run.kind,
            run.factory,
            contact_id=run.contact_id,
            chat_import_id=run.chat_import_id,
            client=run.client,
        )
    except LLMConfigError:
        raise
    except Exception as exc:
        _failure(run, exc)
        raise _Stop from None
    _save_logs(run, group, outcome.results, model)
    if outcome.bad:
        # Proteção do agrupamento (decisão da usuária): dia com problema, sozinho.
        run.report.regrouped_days += len(outcome.bad)
        logger.info(
            "registro: dias refeitos individualmente",
            extra={"contact_id": run.contact_id, "n_days": len(outcome.bad)},
        )
        for day in group:
            if day.day in outcome.bad:
                _call_group(run, [day])


# ---------------------------------------------------------------- ficha


def _update_sheet(run: _Run) -> bool:
    with run.factory() as session:
        sheet = session.scalar(select(CaseSheet).where(CaseSheet.contact_id == run.contact_id))
        logs = session.scalars(
            select(DailyLog)
            .where(DailyLog.contact_id == run.contact_id, DailyLog.sheet_applied.is_(False))
            .order_by(DailyLog.day)
        ).all()
        if not logs and not (sheet is not None and sheet.dirty and sheet.content):
            return False
        previous = records.sheet_content(sheet)
        allowed = case_sheet.known_ids(previous, list(logs))
        alive = dict(
            session.execute(
                select(Message.id, Message.sent_at).where(
                    Message.id.in_(allowed), Message.deleted_at.is_(None)
                )
            ).all()
        )
        stamps = {log.id: log.generated_at for log in logs}
    if not logs:
        return False  # "Desfazer" só tirou fontes: a ficha já foi limpa no gancho
    run.spend()
    try:
        result = case_sheet.generate(
            previous,
            list(logs),
            run.kind,
            set(alive),
            {mid: local_day(at) for mid, at in alive.items()},
            run.factory,
            contact_id=run.contact_id,
            chat_import_id=run.chat_import_id,
            client=run.client,
        )
    except LLMConfigError:
        raise
    except Exception as exc:
        _failure(run, exc)
        raise _Stop from None
    with run.factory() as session:
        contact = _locked_visible(session, run.contact_id)
        if contact is None:
            session.rollback()
            raise _Stop
        sheet = records.ensure_sheet(session, run.contact_id)
        previous_area, previous_category = sheet.suggested_area, sheet.suggested_category
        sheet.content = json.dumps(result.content, ensure_ascii=False)
        sheet.suggested_area = result.area
        sheet.suggested_category = result.category
        sheet.suggested_status = result.status
        sheet.covered_until = contact.covered_until
        sheet.generated_at = run.now
        sheet.model = get_settings().MODEL_SMART[:64]
        sheet.attempts = 0
        sheet.next_attempt_at = None
        for log in session.scalars(select(DailyLog).where(DailyLog.id.in_(stamps))).all():
            if log.generated_at == stamps[log.id]:  # não foi refeito no meio
                log.sheet_applied = True
        client = registration.ensure_client(session, contact)
        _copy_to_client(client, result, previous_area, previous_category)
        session.commit()
    run.report.sheets += 1
    return True


def _copy_to_client(
    client: Client,
    result: case_sheet.SheetResult,
    previous_area: str | None,
    previous_category: str | None,
) -> None:
    """Resumo, próxima ação e pendências vão para o cadastro (planilha, etapa 09).

    Área e categoria só se a advogada não as tiver mudado (o valor atual é vazio ou é a
    sugestão anterior). O STATUS nunca: o sugerido fica só na ficha.
    """
    content = result.content
    client.summary = content["resumo"] or client.summary
    action = content.get("proxima_acao")
    client.next_action = action["texto"] if action else client.next_action
    missing = [d["descricao"] for d in content.get("documentos_faltantes", [])]
    client.pending_items = "; ".join(missing) if missing else None
    if result.area and client.area in (None, previous_area):
        client.area = result.area
    if result.category and client.category in (None, previous_category):
        client.category = result.category


# ---------------------------------------------------------------- rodada por contato


def _latest_import(session: Session, contact_id: int) -> int | None:
    return session.scalar(
        select(func.max(ChatImport.id)).where(
            ChatImport.contact_id == contact_id,
            ChatImport.status == ChatImportStatus.DONE,
            ChatImport.processed_at.is_(None),
        )
    )


def _select_groups(dirty: list[DayText]) -> tuple[list[list[DayText]], int]:
    """(grupos desta rodada em ordem cronológica, dias deixados para depois)."""
    groups = plan_groups(dirty)
    room = get_settings().IMPORT_MAX_LLM_CALLS - 1  # uma chamada fica para a ficha
    if len(groups) <= room:
        return groups, 0
    chosen = groups[-room:]  # os mais recentes; o resto, nas próximas varreduras
    return chosen, sum(len(g) for g in groups[:-room])


# Trava por contato: a cadeia pós-importação e a varredura são jobs separados e não
# podem pagar duas vezes pelos mesmos dias. Trava de TRANSAÇÃO numa sessão própria,
# aberta durante a rodada (sem linhas travadas) e solta ao encerrar, mesmo com erro.
_LOCK_CLASS = 7007


def update_for_contact(
    factory: SessionFactory,
    contact_id: int,
    now: datetime | None = None,
    client: anthropic.Anthropic | None = None,
    report: CaseFilesReport | None = None,
    chat_import_id: int | None = None,
    run_hooks: bool = False,
) -> CaseFilesReport:
    report = report or CaseFilesReport()
    with factory() as guard:
        got = guard.scalar(select(func.pg_try_advisory_xact_lock(_LOCK_CLASS, contact_id)))
        if not got:
            guard.rollback()
            logger.info(
                "ficha/registro: contato em uso; fica para o próximo ciclo",
                extra={"contact_id": contact_id},
            )
            return report
        try:
            return _update(
                factory,
                contact_id,
                now or datetime.now(UTC),
                client,
                report,
                chat_import_id,
                run_hooks,
            )
        finally:
            guard.rollback()  # encerra a transação e solta a trava


def _update(
    factory: SessionFactory,
    contact_id: int,
    now: datetime,
    client: anthropic.Anthropic | None,
    report: CaseFilesReport,
    chat_import_id: int | None,
    run_hooks: bool,
) -> CaseFilesReport:
    with factory() as session:
        contact = _locked_visible(session, contact_id)
        if contact is None:
            session.rollback()
            return report
        sheet = records.ensure_sheet(session, contact_id)
        session.commit()
        if sheet.next_attempt_at and sheet.next_attempt_at > now:
            return report
        kind = _kind(contact)
        _, dirty = _dirty(session, contact_id)
        session.commit()
        ready = [d for d in dirty if d.ready(now)]
        texts = load_texts(session, contact_id, ready)
    report.contacts += 1
    run = _Run(factory, contact_id, kind, chat_import_id, now, client, report)
    groups, _ = _select_groups(texts)
    changed = False
    try:
        for group in groups:
            _call_group(run, group)
        changed = _update_sheet(run)
    except _Stop:
        pass
    _finish(factory, contact_id, now, report)
    if changed and run_hooks:
        for hook in AFTER_SHEET_HOOKS:
            try:
                hook(factory, contact_id, now)
            except Exception as exc:
                logger.error(
                    "ficha: gancho falhou",
                    extra={"contact_id": contact_id, "error_type": type(exc).__name__},
                )
    return report


def _finish(
    factory: SessionFactory, contact_id: int, now: datetime, report: CaseFilesReport
) -> None:
    with factory() as session:
        if _locked_visible(session, contact_id) is None:
            session.rollback()
            return
        days, dirty = _dirty(session, contact_id)
        sheet = records.ensure_sheet(session, contact_id)
        sheet.scanned_at = now
        sheet.scanned_max_message_id = max((max(d.message_ids) for d in days.values()), default=0)
        sheet.pending_days = len(dirty)
        sheet.dirty = False
        ready = sum(1 for d in dirty if d.ready(now))
        records.set_pending_alert(session, contact_id, ready, now)
        session.commit()
    report.pending_days += ready
    if ready:
        logger.info(
            "registro: dias ainda sem resumo",
            extra={"contact_id": contact_id, "n_days": ready},
        )


def pipeline_step(factory: SessionFactory, contact_id: int, now: datetime) -> None:
    """Passo da cadeia pós-importação; o custo fica ligado à importação."""
    with factory() as session:
        import_id = _latest_import(session, contact_id)
    update_for_contact(factory, contact_id, now, chat_import_id=import_id)


# ---------------------------------------------------------------- varredura


def _queue(session: Session, now: datetime, limit: int) -> list[int]:
    newer_message = exists().where(
        Message.contact_id == Contact.id,
        Message.id > func.coalesce(CaseSheet.scanned_max_message_id, 0),
    )
    newly_read = (
        select(Media.id)
        .join(Message, Media.message_id == Message.id)
        .where(Message.contact_id == Contact.id, Media.processed_at > CaseSheet.scanned_at)
        .exists()
    )
    unapplied = exists().where(DailyLog.contact_id == Contact.id, DailyLog.sheet_applied.is_(False))
    return list(
        session.scalars(
            select(Contact.id)
            .outerjoin(CaseSheet, CaseSheet.contact_id == Contact.id)
            .where(
                visible_contact(),
                Contact.content_purged_at.is_(None),
                or_(CaseSheet.next_attempt_at.is_(None), CaseSheet.next_attempt_at <= now),
                or_(
                    CaseSheet.id.is_(None),
                    CaseSheet.scanned_at.is_(None),
                    CaseSheet.dirty.is_(True),
                    CaseSheet.pending_days > 0,
                    newer_message,
                    newly_read,
                    unapplied,
                ),
            )
            .order_by(Contact.id)
            .limit(limit)
        ).all()
    )


def update_pending(
    factory: SessionFactory,
    now: datetime | None = None,
    client: anthropic.Anthropic | None = None,
) -> CaseFilesReport:
    """Varredura periódica: rede de segurança da cadeia e continuação dos dias antigos."""
    now = now or datetime.now(UTC)
    report = CaseFilesReport()
    if not budget.allows(factory, now):
        report.paused = True
        return report
    with factory() as session:
        ids = _queue(session, now, get_settings().CASE_FILES_BATCH)
    for contact_id in ids:
        try:
            update_for_contact(factory, contact_id, now, client, report, run_hooks=True)
        except LLMConfigError:
            logger.error("ficha/registro suspenso: chave de API ausente")
            break
        except Exception as exc:
            logger.error(
                "ficha/registro: contato falhou; nova tentativa no próximo ciclo",
                extra={"contact_id": contact_id, "error_type": type(exc).__name__},
            )
        if report.paused:
            break
    return report


def pending_days(session: Session, contact_id: int) -> int:
    """Para o painel (etapa 11): dias antigos ainda sem resumo."""
    value = session.scalar(select(CaseSheet.pending_days).where(CaseSheet.contact_id == contact_id))
    return value or 0
