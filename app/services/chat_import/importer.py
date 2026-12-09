"""Grava uma conversa exportada: deduplica, preenche mídias e cria mensagens `export`."""

from __future__ import annotations

import hashlib
from collections import Counter
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from app.core.crypto import hmac_digest
from app.domain.models import (
    Contact,
    Media,
    MediaStatus,
    Message,
    MessageDirection,
    MessageOrigin,
    SystemAlert,
)
from app.services.chat_import.archive import ChatArchive
from app.services.chat_import.errors import BLOCKED_PT, ImportRefusedError
from app.services.chat_import.pairing import DELETED, PLACEHOLDER, WINDOW, Incoming, pair
from app.services.chat_import.parser import (
    ParsedChat,
    ParsedMessage,
    attachment_type,
    normalize_text,
)
from app.services.media import storage
from app.services.media.download import SKIP_DOWNLOAD_TYPES
from app.services.media.policy import is_processable
from app.services.whatsapp.ingest import EXPORT_WAMID_PREFIX, lock_and_check_blocked


def _message_type(msg: ParsedMessage) -> str:
    if msg.kind == "media":
        return attachment_type(msg.attachment or "")[0]
    if msg.kind == "omitted":
        return msg.media_type or PLACEHOLDER
    return DELETED if msg.kind == "deleted" else "text"


class _MediaWriter:
    """Salva anexos e lembra os caminhos, para apagá-los se a transação falhar."""

    def __init__(self, archive: ChatArchive, contact: Contact, now: datetime) -> None:
        self.archive = archive
        self.contact = contact
        self.now = now
        self.paths: list[str] = []

    def has(self, msg: ParsedMessage) -> bool:
        return msg.kind == "media" and msg.attachment in self.archive.names

    def fill(self, row: Media, msg: ParsedMessage, mtype: str) -> bool:
        """Preenche a linha com o anexo. False se o zip não traz o arquivo."""
        if not self.has(msg):
            return False
        name = msg.attachment or ""
        row.mime_type = attachment_type(name)[1]
        row.filename = name
        row.attempts = 0
        row.next_attempt_at = None
        row.last_error_type = None
        row.processed_at = None
        if mtype in SKIP_DOWNLOAD_TYPES:
            row.status = MediaStatus.SKIPPED
            row.processed_at = self.now
            return True
        data = self.archive.read_media(name)
        path = storage.save_encrypted(data, self.now)
        self.paths.append(path)
        row.storage_path = path
        row.file_sha256 = hashlib.sha256(data).hexdigest()
        row.file_size = len(data)
        row.downloaded_at = self.now
        row.status = (
            MediaStatus.DOWNLOADED
            if is_processable(self.contact)
            else MediaStatus.AWAITING_CLASSIFICATION
        )
        return True


def _fillable(row: Media) -> bool:
    return row.status == MediaStatus.UNAVAILABLE or (
        row.status == MediaStatus.FAILED and row.storage_path is None
    )


def _merge(session: Session, msg: Message, parsed: ParsedMessage, writer: _MediaWriter) -> bool:
    """Completa a mensagem existente com o que falta. True se ganhou mídia."""
    if msg.deleted_at is not None or parsed.kind not in ("media", "omitted"):
        return False
    filled = False
    if writer.has(parsed):
        row = next((m for m in msg.media if _fillable(m)), None)
        if row is None and not msg.media:
            row = Media(message=msg, status=MediaStatus.UNAVAILABLE)
            session.add(row)
        if row is not None:
            was_failed = row.status == MediaStatus.FAILED
            mtype = _message_type(parsed)
            filled = writer.fill(row, parsed, mtype)
            if msg.type == PLACEHOLDER:
                msg.type = mtype
            if was_failed:
                session.execute(
                    update(SystemAlert)
                    .where(
                        SystemAlert.code == f"media_download_failed:{row.id}",
                        SystemAlert.resolved_at.is_(None),
                    )
                    .values(resolved_at=writer.now)
                )
    if parsed.text and not msg.text and msg.edited_at is None:
        msg.text = parsed.text
        if msg.media and not msg.media[0].caption:
            msg.media[0].caption = parsed.text
    return filled


def _existing(session: Session, contact: Contact, chat: ParsedChat) -> list[Message]:
    first = min(m.sent_at for m in chat.messages) - WINDOW
    last = max(m.sent_at for m in chat.messages) + WINDOW
    return list(
        session.scalars(
            select(Message)
            .where(Message.contact_id == contact.id, Message.sent_at.between(first, last))
            .options(selectinload(Message.media))
        ).all()
    )


def _incoming(chat: ParsedChat, contact_author: str, sha=lambda _m: None) -> list[Incoming]:
    return [
        Incoming(
            direction=(MessageDirection.IN if m.author == contact_author else MessageDirection.OUT),
            sent_at=m.sent_at,
            type=_message_type(m),
            text=m.text,
            sha256=sha(m),
        )
        for m in chat.messages
    ]


def overlaps(session: Session, contact: Contact, contact_author: str, chat: ParsedChat) -> bool:
    """O arquivo tem ao menos uma mensagem já gravada para o contato (deduplicação D31)?

    Usado para confirmar a associação pelo alias (D43): o título igual não basta.
    """
    existing = _existing(session, contact, chat)
    if not existing:
        return False
    incoming = _incoming(chat, contact_author)
    matched = pair(incoming, existing)
    return any(incoming[i].type != DELETED for i in matched)


def import_chat(
    session: Session,
    contact: Contact,
    contact_author: str,
    chat: ParsedChat,
    archive: ChatArchive,
    written: list[str],
    now: datetime | None = None,
    chat_import_id: int | None = None,
) -> Counter:
    """Importa dentro da transação do chamador (que faz commit ou rollback).

    `written` recebe os arquivos gravados; em caso de erro, o chamador os apaga.
    `chat_import_id` marca as mensagens criadas (o "Desfazer" remove só estas).
    """
    now = now or datetime.now(UTC)
    if lock_and_check_blocked(session, contact):
        raise ImportRefusedError(BLOCKED_PT)
    writer = _MediaWriter(archive, contact, now)
    writer.paths = written
    stats: Counter = Counter()

    existing = _existing(session, contact, chat)
    # Só vale ler os anexos duas vezes se houver arquivo conhecido para comparar.
    compare = any(m.file_sha256 for msg in existing for m in msg.media)

    def sha(msg: ParsedMessage) -> str | None:
        if not compare or not writer.has(msg):
            return None
        return hashlib.sha256(archive.read_media(msg.attachment or "")).hexdigest()

    incoming = _incoming(chat, contact_author, sha)
    pairs = pair(incoming, existing)
    known = set(
        session.scalars(
            select(Message.wamid).where(
                Message.contact_id == contact.id,
                func.starts_with(Message.wamid, EXPORT_WAMID_PREFIX),
            )
        )
    )

    occurrences: Counter = Counter()
    for i, (parsed, item) in enumerate(zip(chat.messages, incoming, strict=True)):
        content = parsed.attachment or normalize_text(parsed.text) or item.type
        key = f"{contact.id}|{item.sent_at.isoformat()}|{item.direction}|{content}"
        occurrences[key] += 1
        wamid = EXPORT_WAMID_PREFIX + hmac_digest(f"{key}|{occurrences[key]}")
        if item.type == DELETED:
            stats["ignored"] += 1
            continue
        if i in pairs or wamid in known:
            stats["duplicate"] += 1
            if i in pairs and _merge(session, pairs[i], parsed, writer):
                stats["media"] += 1
            continue
        msg = Message(
            wamid=wamid,
            contact_id=contact.id,
            direction=item.direction,
            origin=MessageOrigin.EXPORT,
            type=item.type,
            text=parsed.text,
            sent_at=item.sent_at,
            chat_import_id=chat_import_id,
        )
        session.add(msg)
        known.add(wamid)
        stats["new"] += 1
        if item.is_media:
            row = Media(message=msg, status=MediaStatus.UNAVAILABLE, caption=parsed.text)
            session.add(row)
            if writer.fill(row, parsed, item.type):
                stats["media"] += 1
    session.flush()
    return stats
