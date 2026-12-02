"""Grava no banco os itens normalizados e processa a fila de eventos brutos.

Idempotência em dois níveis:
1. `RawEvent.payload_hash` (HMAC do corpo bruto) descarta reenvios idênticos da Meta;
2. `Message.wamid` único descarta a mesma mensagem vinda por caminhos diferentes
   (tempo real e histórico, por exemplo).

Fila: a própria tabela `raw_events` (`SELECT ... FOR UPDATE SKIP LOCKED`), uma
transação por evento. Edição ou remoção que chega antes da mensagem original
gera nova tentativa com recuo exponencial.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.crypto import hmac_digest
from app.domain.models import (
    Contact,
    ContactClassification,
    HistorySyncChunk,
    Media,
    MediaStatus,
    Message,
    MessageOrigin,
    RawEvent,
    SystemAlert,
)
from app.services.chat_import.pairing import WINDOW, Incoming, pair
from app.services.media.policy import is_blocked
from app.services.whatsapp.normalize import (
    Alert,
    ContactNameSync,
    HistoryMediaUpdate,
    HistoryProgress,
    MessageEdit,
    MessageRevoke,
    MessageUpsert,
    NormalizeResult,
    normalize,
)
from app.services.whatsapp.raw_retention import clean, finish_payload

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
CONTACT_LOCK_CLASS = 4004
EXPORT_WAMID_PREFIX = "export:"


class OriginalNotYetReceivedError(Exception):
    """Edição/remoção de mensagem que ainda não está no banco."""


# ---------------------------------------------------------------- contatos


def _find_contact(session: Session, wa_id: str) -> Contact | None:
    return session.scalar(select(Contact).where(Contact.wa_id_hash == hmac_digest(wa_id)))


def get_or_create_contact(session: Session, wa_id: str) -> Contact:
    contact = _find_contact(session, wa_id)
    if contact is not None:
        return contact
    phone = None if wa_id.startswith("user:") else wa_id
    session.execute(
        pg_insert(Contact)
        .values(
            wa_id_hash=hmac_digest(wa_id),
            wa_id=wa_id,
            phone=phone,
            classification=ContactClassification.UNKNOWN,
            excluded=False,
        )
        .on_conflict_do_nothing(index_elements=["wa_id_hash"])
    )
    contact = _find_contact(session, wa_id)
    assert contact is not None  # noqa: S101 - acabou de ser inserido
    return contact


def lock_contact_messages(session: Session, contact_id: int) -> None:
    """Serializa, por contato, a gravação por webhook e por importação (deduplicação)."""
    session.execute(select(func.pg_advisory_xact_lock(CONTACT_LOCK_CLASS, contact_id)))


def _blocked(contact: Contact | None) -> bool:
    """Contato na lista de exclusão ou pessoal: o conteúdo é descartado."""
    return contact is not None and is_blocked(contact)


def lock_and_check_blocked(session: Session, contact: Contact) -> bool:
    """Trava o contato e relê: o bloqueio pode ter saído enquanto esperávamos.

    Depois de um bloqueio confirmado, nenhuma gravação passa daqui; o expurgo espera
    as que já tinham passado.
    """
    lock_contact_messages(session, contact.id)
    session.refresh(contact)
    return is_blocked(contact)


# ---------------------------------------------------------------- mensagens


def _media_row(message_id: int, ref) -> Media:
    return Media(
        message_id=message_id,
        wa_media_id=ref.wa_media_id,
        mime_type=ref.mime_type,
        sha256=ref.sha256,
        caption=ref.caption,
        filename=ref.filename,
        status=MediaStatus.PENDING if ref.available else MediaStatus.UNAVAILABLE,
    )


def _adopt_export(
    session: Session, item: MessageUpsert, contact_id: int, raw_event_id: int | None
) -> bool:
    """Mensagem que já veio de um export: recebe o wamid real em vez de duplicar.

    Assim, edições e remoções futuras encontram a mensagem. A mídia importada fica.
    """
    candidates = session.scalars(
        select(Message).where(
            Message.contact_id == contact_id,
            Message.origin == MessageOrigin.EXPORT,
            Message.wamid.startswith(EXPORT_WAMID_PREFIX),
            Message.sent_at.between(item.sent_at - WINDOW, item.sent_at + WINDOW),
        )
    ).all()
    if not candidates or _find_message(session, item.wamid) is not None:
        return False
    incoming = Incoming(item.direction, item.sent_at, item.type, item.text)
    msg = pair([incoming], candidates).get(0)
    if msg is None:
        return False
    msg.wamid = item.wamid
    msg.sent_at = item.sent_at  # a hora da API tem segundos
    msg.raw_event_id = raw_event_id
    if msg.type == "media_placeholder":
        msg.type = item.type
    if item.media is not None:
        rows = [m for m in msg.media if m.status == MediaStatus.UNAVAILABLE]
        if rows and item.media.available:
            rows[0].wa_media_id = item.media.wa_media_id
            rows[0].mime_type = item.media.mime_type
            rows[0].sha256 = item.media.sha256
            rows[0].filename = item.media.filename
            rows[0].status = MediaStatus.PENDING
        if not msg.text and item.text:
            msg.text = item.text
            if msg.media:
                msg.media[0].caption = item.media.caption
    session.flush()
    return True


def _insert_message(
    session: Session, item: MessageUpsert, raw_event_id: int | None, stats: Counter
) -> None:
    contact = _find_contact(session, item.wa_id)
    if _blocked(contact):
        stats["blocked"] += 1
        return
    contact = contact or get_or_create_contact(session, item.wa_id)
    if lock_and_check_blocked(session, contact):
        stats["blocked"] += 1
        return
    if item.profile_name and contact.profile_name != item.profile_name:
        contact.profile_name = item.profile_name

    if _adopt_export(session, item, contact.id, raw_event_id):
        stats["adopted_export"] += 1
        return
    msg = Message(
        wamid=item.wamid,
        contact_id=contact.id,
        direction=item.direction,
        origin=item.origin,
        type=item.type,
        text=item.text,
        sent_at=item.sent_at,
        raw_event_id=raw_event_id,
    )
    savepoint = session.begin_nested()
    session.add(msg)
    try:
        session.flush()
    except IntegrityError:  # duplicado (wamid único)
        savepoint.rollback()
        stats["duplicate"] += 1
        return
    savepoint.commit()
    if item.media is not None:
        session.add(_media_row(msg.id, item.media))
    stats["message"] += 1


def _find_message(session: Session, wamid: str) -> Message | None:
    return session.scalar(select(Message).where(Message.wamid == wamid))


def _apply_history_media(
    session: Session, item: HistoryMediaUpdate, raw_event_id: int | None, stats: Counter
) -> None:
    data = item.message
    msg = _find_message(session, data.wamid)
    if msg is None:
        _insert_message(session, data, raw_event_id, stats)
        return
    if lock_and_check_blocked(session, msg.contact):
        stats["blocked"] += 1
        return
    if data.media is not None:
        pending = [m for m in msg.media if m.status == MediaStatus.UNAVAILABLE]
        if pending:
            row = pending[0]
            row.wa_media_id = data.media.wa_media_id
            row.mime_type = data.media.mime_type
            row.sha256 = data.media.sha256
            row.caption = data.media.caption
            row.filename = data.media.filename
            row.status = MediaStatus.PENDING if data.media.available else MediaStatus.UNAVAILABLE
        elif not msg.media:
            session.add(_media_row(msg.id, data.media))
    if msg.type == "media_placeholder":
        msg.type = data.type
    if not msg.text and data.text:
        msg.text = data.text
    stats["history_media"] += 1


def _apply_edit(session: Session, item: MessageEdit, strict: bool, stats: Counter) -> None:
    msg = _find_message(session, item.original_wamid)
    if msg is None:
        if _blocked(_find_contact(session, item.wa_id)):
            stats["blocked"] += 1
            return
        if strict:
            raise OriginalNotYetReceivedError
        stats["orphan"] += 1
        return
    if lock_and_check_blocked(session, msg.contact):
        stats["blocked"] += 1
        return
    if msg.deleted_at is not None:
        return
    if msg.original_text is None and msg.edited_at is None:
        msg.original_text = msg.text
    msg.text = item.new_text
    msg.edited_at = item.edited_at
    stats["edit"] += 1


def _apply_revoke(session: Session, item: MessageRevoke, strict: bool, stats: Counter) -> None:
    msg = _find_message(session, item.original_wamid)
    if msg is None:
        if _blocked(_find_contact(session, item.wa_id)):
            stats["blocked"] += 1
            return
        if strict:
            raise OriginalNotYetReceivedError
        stats["orphan"] += 1
        return
    # Vale também na carência: o texto apagado não pode voltar no "Desfazer".
    # O registro fica (para a linha do tempo), mas o conteúdo apagado é descartado.
    msg.text = None
    msg.original_text = None
    msg.deleted_at = item.deleted_at
    for media in msg.media:
        media.caption = None
    stats["revoke"] += 1


# ---------------------------------------------------------------- demais itens


def _apply_contact_sync(session: Session, item: ContactNameSync, stats: Counter) -> None:
    contact = _find_contact(session, item.wa_id)
    if _blocked(contact):
        stats["blocked"] += 1
        return
    if item.action == "remove":
        if contact is not None and not lock_and_check_blocked(session, contact):
            contact.saved_name = None
            contact.saved_name_removed_at = item.at
            stats["contact_remove"] += 1
        return
    contact = contact or get_or_create_contact(session, item.wa_id)
    if lock_and_check_blocked(session, contact):
        stats["blocked"] += 1
        return
    contact.saved_name = item.saved_name
    contact.saved_name_removed_at = None
    stats["contact_add"] += 1


def _apply_progress(
    session: Session, item: HistoryProgress, raw_event_id: int | None, stats: Counter
) -> None:
    session.execute(
        pg_insert(HistorySyncChunk)
        .values(
            phase=item.phase,
            chunk_order=item.chunk_order,
            progress=item.progress,
            message_count=item.message_count,
            raw_event_id=raw_event_id,
        )
        .on_conflict_do_nothing(constraint="uq_history_phase_chunk")
    )
    stats["history_chunk"] += 1


def create_alert(session: Session, code: str, kind: str, message_pt: str) -> None:
    """Abre um alerta para o painel (um aberto por código)."""
    session.execute(
        pg_insert(SystemAlert)
        .values(code=code, kind=kind, message_pt=message_pt)
        .on_conflict_do_nothing(
            index_elements=["code"], index_where=SystemAlert.resolved_at.is_(None)
        )
    )


def apply(
    session: Session, result: NormalizeResult, raw_event_id: int | None, strict: bool = True
) -> Counter:
    """Grava os itens. `strict=False` ignora edições/remoções sem original."""
    stats: Counter = Counter()
    for item in result.items:
        match item:
            case MessageUpsert():
                _insert_message(session, item, raw_event_id, stats)
            case HistoryMediaUpdate():
                _apply_history_media(session, item, raw_event_id, stats)
            case MessageEdit():
                _apply_edit(session, item, strict, stats)
            case MessageRevoke():
                _apply_revoke(session, item, strict, stats)
            case ContactNameSync():
                _apply_contact_sync(session, item, stats)
            case HistoryProgress():
                _apply_progress(session, item, raw_event_id, stats)
            case Alert():
                create_alert(session, item.code, item.kind, item.message_pt)
                stats["alert"] += 1
        session.flush()
    stats["ignored_group"] += result.ignored_group
    stats["ignored_other"] += result.ignored_other
    return stats


# ---------------------------------------------------------------- fila


@dataclass
class QueueReport:
    processed: int = 0
    retried: int = 0
    failed: int = 0


def _backoff(attempts: int) -> timedelta:
    return timedelta(minutes=2**attempts)


def _claim_next(session: Session, now: datetime) -> RawEvent | None:
    return session.scalar(
        select(RawEvent)
        .where(
            RawEvent.processed.is_(False),
            RawEvent.payload.is_not(None),
            RawEvent.attempts < MAX_ATTEMPTS,
            or_(RawEvent.next_attempt_at.is_(None), RawEvent.next_attempt_at <= now),
        )
        .order_by(RawEvent.received_at, RawEvent.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )


def _mark_done(session: Session, event: RawEvent, now: datetime) -> None:
    finish_payload(session, event)
    event.processed = True
    event.processed_at = now
    event.last_error_type = None
    event.next_attempt_at = None


def process_one(session: Session, now: datetime | None = None) -> str | None:
    """Processa um evento da fila. Devolve 'processed', 'retry', 'failed' ou None (vazia)."""
    now = now or datetime.now(UTC)
    event = _claim_next(session, now)
    if event is None:
        session.rollback()
        return None
    event_id = event.id
    final_attempt = event.attempts + 1 >= MAX_ATTEMPTS
    try:
        with session.begin_nested():
            result = normalize(json.loads(event.payload or "{}"))
            stats = apply(session, result, event_id, strict=not final_attempt)
        _mark_done(session, event, now)
        if stats["orphan"]:
            create_alert(
                session,
                code=f"orphan_edit:{event_id}",
                kind="technical",
                message_pt=(
                    "Uma edição ou remoção chegou sem a mensagem original. "
                    "Ela foi ignorada depois de várias tentativas."
                ),
            )
        session.commit()
        logger.info(
            "evento bruto processado",
            extra={"raw_event_id": event_id, **{f"n_{k}": v for k, v in stats.items()}},
        )
        return "processed"
    except Exception as exc:
        event.attempts += 1
        event.first_failed_at = event.first_failed_at or now
        event.last_error_type = type(exc).__name__[:64]
        if event.attempts >= MAX_ATTEMPTS:
            event.next_attempt_at = None
            create_alert(
                session,
                code=f"raw_event_failed:{event_id}",
                kind="technical",
                message_pt="Um evento do WhatsApp não pôde ser processado. Veja o runbook.",
            )
            outcome = "failed"
        else:
            event.next_attempt_at = now + _backoff(event.attempts)
            outcome = "retry"
        session.commit()
        logger.warning(
            "evento bruto com erro",
            extra={
                "raw_event_id": event_id,
                "error_type": type(exc).__name__,
                "attempts": event.attempts,
                "outcome": outcome,
            },
        )
        return outcome


def process_pending(
    session_factory: Callable[[], Session], limit: int = 500, now: datetime | None = None
) -> QueueReport:
    """Esvazia a fila (até `limit` eventos), uma transação por evento."""
    report = QueueReport()
    for _ in range(limit):
        with session_factory() as session:
            outcome = process_one(session, now)
        if outcome is None:
            break
        if outcome == "processed":
            report.processed += 1
        elif outcome == "retry":
            report.retried += 1
        else:
            report.failed += 1
    return report


def _payload_to_store(session: Session, body: bytes) -> tuple[str | None, bool]:
    """Nada de contato bloqueado é guardado. Na dúvida, o evento inteiro vai para a fila."""
    text = body.decode("utf-8")
    try:
        payload = json.loads(text)
        outcome, cleaned = clean(session, payload)
    except ValueError:
        return text, False
    if outcome == "redacted":
        return json.dumps(cleaned, ensure_ascii=False), False
    if outcome == "empty":
        return None, True
    if outcome == "unsafe":
        logger.warning("evento com contato bloqueado em formato desconhecido; segue na fila")
    return text, False


def store_raw_event(session: Session, body: bytes, provider: str) -> tuple[int | None, bool]:
    """Grava o corpo bruto cifrado, idempotente. Devolve (id, duplicado)."""
    payload_hash = hmac_digest(body)  # sempre do corpo original
    payload, done = _payload_to_store(session, body)
    row_id = session.scalar(
        pg_insert(RawEvent)
        .values(
            source="webhook",
            provider=provider,
            payload=payload,
            payload_hash=payload_hash,
            processed=done,
            processed_at=datetime.now(UTC) if done else None,
            attempts=0,
        )
        .on_conflict_do_nothing(index_elements=["payload_hash"])
        .returning(RawEvent.id)
    )
    session.commit()
    if row_id is not None:
        return row_id, False
    existing = session.scalar(select(RawEvent.id).where(RawEvent.payload_hash == payload_hash))
    return existing, True


__all__ = [
    "MAX_ATTEMPTS",
    "OriginalNotYetReceivedError",
    "QueueReport",
    "apply",
    "create_alert",
    "process_one",
    "process_pending",
    "store_raw_event",
]
