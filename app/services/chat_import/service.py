"""Ciclo de vida da importação: análise, confirmação, execução e limpeza."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.models import (
    ChatImport,
    ChatImportStatus,
    ClassificationSource,
    Contact,
    ContactClassification,
)
from app.services.chat_import import staging
from app.services.chat_import.archive import ChatArchive
from app.services.chat_import.contacts import (
    contacts_by_phone,
    phone_variants,
    suggestions_by_name,
)
from app.services.chat_import.errors import BLOCKED_PT, ImportRefusedError
from app.services.chat_import.importer import import_chat
from app.services.chat_import.parser import ParsedChat, parse_chat
from app.services.media.policy import delete_files, is_blocked
from app.services.whatsapp.ingest import create_alert, get_or_create_contact

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
ORPHAN_AGE = timedelta(hours=24)


@dataclass
class ImportReport:
    done: int = 0
    retried: int = 0
    failed: int = 0
    expired: int = 0
    orphans: int = 0


def _authors(chat_import: ChatImport) -> list[str]:
    return json.loads(chat_import.authors or "[]")


def _suggestion_ids(chat_import: ChatImport) -> list[int]:
    return json.loads(chat_import.suggestions or "[]")


def finish(chat_import: ChatImport, status: ChatImportStatus, now: datetime) -> str | None:
    """Encerra e limpa os dados pessoais. O chamador apaga o arquivo DEPOIS do commit."""
    path = chat_import.storage_path
    chat_import.status = status
    chat_import.finished_at = now
    chat_import.next_attempt_at = None
    chat_import.storage_path = None
    chat_import.title = None
    chat_import.authors = None
    chat_import.contact_author = None
    chat_import.new_phone = None
    chat_import.suggestions = None
    return path


# ---------------------------------------------------------------- análise


def create_import(session: Session, rel_path: str) -> ChatImport:
    """Analisa o zip em espera e cria a importação. Em qualquer erro, apaga o zip."""
    try:
        with ChatArchive(staging.open_reader(rel_path)) as archive:
            chat = parse_chat(archive.read_chat())
            title = archive.title
        chat_import = _build(session, rel_path, chat, title)
        session.add(chat_import)
        session.commit()
    except BaseException:
        session.rollback()
        staging.delete(rel_path)
        raise
    logger.info(
        "importação: arquivo recebido",
        extra={
            "chat_import_id": chat_import.id,
            "status": chat_import.status.value,
            "n_messages": chat_import.message_count,
            "n_media": chat_import.media_count,
        },
    )
    return chat_import


def _build(session: Session, rel_path: str, chat: ParsedChat, title: str | None) -> ChatImport:
    authors = chat.authors
    item = ChatImport(
        status=ChatImportStatus.AWAITING_CONFIRMATION,
        storage_path=rel_path,
        title=title,
        authors=json.dumps(authors, ensure_ascii=False),
        export_format=chat.export_format,
        message_count=len(chat.messages),
        media_count=sum(m.kind == "media" for m in chat.messages),
        first_at=min(m.sent_at for m in chat.messages),
        last_at=max(m.sent_at for m in chat.messages),
    )
    matches = {a: contacts_by_phone(session, a) for a in authors}
    phone_authors = [a for a in authors if phone_variants(a)]
    by_phone = {c.id: c for found in matches.values() for c in found}
    for c in contacts_by_phone(session, title):
        by_phone[c.id] = c
    if any(is_blocked(c) for c in by_phone.values()):
        raise ImportRefusedError(BLOCKED_PT)

    # Só o telefone, apontando para um único contato e para um único autor, associa sozinho.
    if len(by_phone) == 1 and len(phone_authors) == 1 and matches[phone_authors[0]]:
        item.contact_id = next(iter(by_phone))
        item.contact_author = phone_authors[0]
        item.status = ChatImportStatus.QUEUED
        return item

    names = [n for n in (title, *authors) if n and not phone_variants(n)]
    found = list(by_phone.values()) + suggestions_by_name(session, names)
    item.suggestions = json.dumps(list(dict.fromkeys(c.id for c in found)))
    if not by_phone:
        item.new_phone = next(
            (v[0] for v in map(phone_variants, (title, *authors)) if v),
            None,
        )
    return item


# ---------------------------------------------------------------- confirmação


@dataclass(frozen=True)
class Suggestion:
    contact_id: int
    name: str
    phone: str
    classification: str


def suggestions(session: Session, chat_import: ChatImport) -> list[Suggestion]:
    out = []
    for cid in _suggestion_ids(chat_import):
        contact = session.get(Contact, cid)
        if contact is None or is_blocked(contact):
            continue
        out.append(
            Suggestion(
                cid,
                contact.saved_name or contact.profile_name or "(sem nome)",
                contact.phone or "(sem telefone)",
                contact.classification.value,
            )
        )
    return out


def _pending(session: Session, import_id: int) -> ChatImport:
    item = session.get(ChatImport, import_id, with_for_update=True)
    if item is None or item.status != ChatImportStatus.AWAITING_CONFIRMATION:
        raise ImportRefusedError("Esta importação não está aguardando confirmação.")
    return item


def _refuse_blocked(session: Session, item: ChatImport) -> None:
    path = finish(item, ChatImportStatus.CANCELLED, datetime.now(UTC))
    session.commit()
    staging.delete(path)
    raise ImportRefusedError(BLOCKED_PT)


def set_phone(session: Session, import_id: int, phone: str) -> None:
    """Procura o contato pelo telefone digitado. Ainda falta confirmar na tela."""
    item = _pending(session, import_id)
    variants = phone_variants(phone)
    if not variants:
        raise ImportRefusedError("Telefone inválido. Use DDD + número.")
    found = contacts_by_phone(session, phone)
    if any(is_blocked(c) for c in found):
        _refuse_blocked(session, item)
    if found:
        item.suggestions = json.dumps(
            list(dict.fromkeys([c.id for c in found] + _suggestion_ids(item)))
        )
        item.new_phone = None
    else:
        item.new_phone = variants[0]
    session.commit()


def confirm(
    session: Session,
    import_id: int,
    contact_id: int | None,
    author_index: int,
    classification: str | None = None,
) -> None:
    """A advogada confirma o contato. `contact_id=None` cria o contato do telefone informado."""
    item = _pending(session, import_id)
    authors = _authors(item)
    if not 0 <= author_index < len(authors):
        # Uma conversa só com mensagens do escritório: ninguém é o contato.
        if not (author_index == -1 and len(authors) == 1):
            raise ImportRefusedError("Escolha quem é o cliente na conversa.")
        item.contact_author = ""
    else:
        item.contact_author = authors[author_index]
    if contact_id is not None:
        if contact_id not in _suggestion_ids(item):
            raise ImportRefusedError("Escolha um dos contatos da tela.")
        contact = session.get(Contact, contact_id)
    elif item.new_phone:
        found = contacts_by_phone(session, item.new_phone)
        if found:  # o contato surgiu depois: mostrar antes de confirmar
            item.suggestions = json.dumps(
                list(dict.fromkeys([c.id for c in found] + _suggestion_ids(item)))
            )
            item.new_phone = None
            item.contact_author = None
            session.commit()
            raise ImportRefusedError("Este telefone já tem contato. Confira e confirme de novo.")
        contact = get_or_create_contact(session, item.new_phone)
    else:
        raise ImportRefusedError("Escolha um contato ou informe o telefone.")
    if contact is None:
        raise ImportRefusedError("O contato não existe mais.")
    if is_blocked(contact):
        _refuse_blocked(session, item)
    if classification in ("client", "lead") and (
        contact.classification in (ContactClassification.UNKNOWN, ContactClassification.UNCERTAIN)
    ):
        contact.classification = ContactClassification(classification)
        contact.classification_source = ClassificationSource.MANUAL
        contact.classification_confidence = None
        contact.classification_reason = None
        contact.classified_at = datetime.now(UTC)
    item.contact_id = contact.id
    item.status = ChatImportStatus.QUEUED
    session.commit()
    logger.info(
        "importação: confirmada", extra={"chat_import_id": item.id, "contact_id": contact.id}
    )


def cancel(session: Session, import_id: int) -> None:
    item = session.get(ChatImport, import_id, with_for_update=True)
    if item is None or item.status not in (
        ChatImportStatus.AWAITING_CONFIRMATION,
        ChatImportStatus.QUEUED,
    ):
        raise ImportRefusedError("Esta importação já terminou.")
    path = finish(item, ChatImportStatus.CANCELLED, datetime.now(UTC))
    session.commit()
    staging.delete(path)


# ---------------------------------------------------------------- execução (worker)


def _run(session: Session, item: ChatImport, written: list[str], now: datetime) -> None:
    contact = session.get(Contact, item.contact_id) if item.contact_id else None
    if contact is None:
        raise ImportRefusedError("O contato não existe mais.")
    if is_blocked(contact):
        raise ImportRefusedError(BLOCKED_PT)
    with ChatArchive(staging.open_reader(item.storage_path or "")) as archive:
        chat = parse_chat(archive.read_chat())
        stats = import_chat(
            session, contact, item.contact_author or "", chat, archive, written, now
        )
    item.n_new = stats["new"]
    item.n_duplicate = stats["duplicate"]
    item.n_media = stats["media"]


def _fail(session: Session, import_id: int, exc: Exception, now: datetime) -> str:
    item = session.get(ChatImport, import_id, with_for_update=True)
    if item is None or item.status != ChatImportStatus.QUEUED:
        session.rollback()
        return "failed"
    item.attempts += 1
    item.last_error_type = type(exc).__name__[:64]
    permanent = isinstance(exc, ImportRefusedError | FileNotFoundError)
    if not permanent and item.attempts < MAX_ATTEMPTS:
        item.next_attempt_at = now + timedelta(minutes=2**item.attempts)
        session.commit()
        return "retried"
    path = finish(item, ChatImportStatus.FAILED, now)
    create_alert(
        session,
        code=f"chat_import_failed:{import_id}",
        kind="technical",
        message_pt=(
            "Uma conversa exportada não pôde ser importada. O arquivo foi apagado do sistema; "
            "exporte de novo, se for necessário."
        ),
    )
    session.commit()
    staging.delete(path)
    return "failed"


def process_one(session: Session, now: datetime | None = None) -> str | None:
    now = now or datetime.now(UTC)
    item = session.scalar(
        select(ChatImport)
        .where(
            ChatImport.status == ChatImportStatus.QUEUED,
            or_(ChatImport.next_attempt_at.is_(None), ChatImport.next_attempt_at <= now),
        )
        .order_by(ChatImport.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if item is None:
        session.rollback()
        return None
    import_id = item.id
    written: list[str] = []
    try:
        _run(session, item, written, now)
        path = finish(item, ChatImportStatus.DONE, now)
        session.commit()
    except Exception as exc:
        session.rollback()
        delete_files(list(written))
        outcome = _fail(session, import_id, exc, now)
        logger.warning(
            "importação: erro",
            extra={
                "chat_import_id": import_id,
                "error_type": type(exc).__name__,
                "outcome": outcome,
            },
        )
        return outcome
    except BaseException:
        session.rollback()
        delete_files(list(written))
        raise
    staging.delete(path)
    logger.info(
        "importação: concluída",
        extra={
            "chat_import_id": import_id,
            "n_new": item.n_new,
            "n_duplicate": item.n_duplicate,
            "n_media": item.n_media,
        },
    )
    return "done"


def cleanup(session: Session, now: datetime) -> tuple[int, int]:
    """Descarta confirmações esquecidas e arquivos órfãos."""
    cutoff = now - timedelta(hours=get_settings().IMPORT_CONFIRM_HOURS)
    stale = session.scalars(
        select(ChatImport)
        .where(
            ChatImport.status == ChatImportStatus.AWAITING_CONFIRMATION,
            ChatImport.created_at < cutoff,
        )
        .with_for_update(skip_locked=True)
    ).all()
    paths = []
    for item in stale:
        paths.append(finish(item, ChatImportStatus.CANCELLED, now))
        create_alert(
            session,
            code=f"chat_import_expired:{item.id}",
            kind="chat_import",
            message_pt=(
                "Uma conversa exportada não foi confirmada a tempo e o arquivo foi apagado. "
                "Envie de novo, se ainda quiser importar."
            ),
        )
    session.commit()
    for path in paths:
        staging.delete(path)
    referenced = {p for p in session.scalars(select(ChatImport.storage_path)) if p is not None}
    orphans = staging.sweep_orphans(referenced, now - ORPHAN_AGE)
    return len(stale), orphans


def process_imports(
    session_factory: Callable[[], Session], limit: int = 20, now: datetime | None = None
) -> ImportReport:
    report = ImportReport()
    for _ in range(limit):
        with session_factory() as session:
            outcome = process_one(session, now)
        if outcome is None:
            break
        setattr(report, outcome, getattr(report, outcome) + 1)
    with session_factory() as session:
        report.expired, report.orphans = cleanup(session, now or datetime.now(UTC))
    return report
