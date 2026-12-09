"""Download imediato da mídia pendente (o ID da Meta vale 7 dias; a URL, 5 minutos).

Toda mídia é baixada e cifrada assim que possível, para todos os contatos (D20).
Depois do download:
- contato cliente/lead → `downloaded` (entra na fila de processamento);
- outros contatos → `awaiting_classification`;
- contato pessoal/excluído → não baixa; `purged`.
Figurinhas não são baixadas (`skipped`).

Fila: a própria tabela `media` (`FOR UPDATE SKIP LOCKED`), uma transação por item.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import not_, or_, select
from sqlalchemy.orm import Session

from app.domain.models import Contact, Media, MediaStatus, Message, MessageOrigin
from app.services.media import storage
from app.services.media.policy import (
    delete_files,
    in_grace_sql,
    is_blocked,
    is_processable,
    is_purge_due,
    purge_media_row,
)
from app.services.whatsapp.ingest import create_alert
from app.services.whatsapp.provider import (
    ProviderNotConfiguredError,
    WhatsAppProvider,
    get_provider,
)

logger = logging.getLogger(__name__)

DOWNLOAD_MAX_ATTEMPTS = 6  # recuo 2, 4, 8, 16, 32 min: bem dentro dos 7 dias do ID
SKIP_DOWNLOAD_TYPES = frozenset({"sticker"})


@dataclass
class DownloadReport:
    downloaded: int = 0
    awaiting: int = 0
    purged: int = 0
    skipped: int = 0
    retried: int = 0
    failed: int = 0
    held: int = 0


def _claim_next(session: Session, now: datetime) -> Media | None:
    return session.scalar(
        select(Media)
        .join(Message, Media.message_id == Message.id)
        .join(Contact, Message.contact_id == Contact.id)
        .where(
            not_(in_grace_sql(now)),  # carência: nem processa, nem apaga
            Media.status == MediaStatus.PENDING,
            # Mídia de export já chega com o arquivo: nunca se pede nada à Meta (05b).
            Message.origin != MessageOrigin.EXPORT,
            Media.attempts < DOWNLOAD_MAX_ATTEMPTS,
            or_(Media.next_attempt_at.is_(None), Media.next_attempt_at <= now),
        )
        .order_by(Media.id)
        .limit(1)
        .with_for_update(of=Media, skip_locked=True)
    )


def _register_failure(session: Session, media: Media, exc: Exception, now: datetime) -> str:
    media.attempts += 1
    media.last_error_type = type(exc).__name__[:64]
    if media.attempts >= DOWNLOAD_MAX_ATTEMPTS:
        media.status = MediaStatus.FAILED
        media.next_attempt_at = None
        media.processed_at = now
        create_alert(
            session,
            code=f"media_download_failed:{media.id}",
            kind="technical",
            message_pt=(
                "Uma mídia do WhatsApp não pôde ser baixada depois de várias tentativas. "
                "Peça ao cliente para reenviar, se ela for importante."
            ),
        )
        return "failed"
    media.next_attempt_at = now + timedelta(minutes=2**media.attempts)
    return "retry"


def download_one(
    session: Session, provider: WhatsAppProvider | None = None, now: datetime | None = None
) -> str | None:
    """Baixa um item. Devolve o resultado ou None se a fila estiver vazia."""
    now = now or datetime.now(UTC)
    media = _claim_next(session, now)
    if media is None:
        session.rollback()
        return None
    media_id = media.id
    message: Message = media.message
    contact = message.contact

    if is_blocked(contact) and not is_purge_due(contact, now):
        session.rollback()  # entrou em carência agora: fica como está
        return "held"
    if is_blocked(contact) or message.deleted_at is not None:
        path = purge_media_row(media, now)
        session.commit()
        delete_files([path])
        outcome = "purged"
    elif message.type in SKIP_DOWNLOAD_TYPES or not media.wa_media_id:
        media.status = MediaStatus.SKIPPED
        media.processed_at = now
        session.commit()
        outcome = "skipped"
    else:
        try:
            data, mime = (provider or get_provider()).download_media(media.wa_media_id)
        except ProviderNotConfiguredError:
            # Configuração ausente não é culpa da mídia: não gasta tentativa.
            session.rollback()
            raise
        except Exception as exc:
            outcome = _register_failure(session, media, exc, now)
            session.commit()
            logger.warning(
                "mídia: download com erro",
                extra={
                    "media_id": media_id,
                    "error_type": type(exc).__name__,
                    "attempts": media.attempts,
                    "outcome": outcome,
                },
            )
            return outcome
        rel_path = storage.save_encrypted(data, now)
        try:
            media.storage_path = rel_path
            media.file_sha256 = hashlib.sha256(data).hexdigest()
            media.file_size = len(data)
            media.mime_type = media.mime_type or mime
            media.downloaded_at = now
            media.attempts = 0
            media.next_attempt_at = None
            media.last_error_type = None
            if is_processable(contact):
                media.status = MediaStatus.DOWNLOADED
                outcome = "downloaded"
            else:
                media.status = MediaStatus.AWAITING_CLASSIFICATION
                outcome = "awaiting"
            session.commit()
        except BaseException:
            session.rollback()
            storage.delete(rel_path)  # sem registro no banco, o arquivo não pode ficar
            raise
    logger.info("mídia: download", extra={"media_id": media_id, "outcome": outcome})
    return outcome


def download_pending(
    session_factory: Callable[[], Session],
    limit: int = 200,
    provider: WhatsAppProvider | None = None,
    now: datetime | None = None,
) -> DownloadReport:
    """Esvazia a fila de download (até `limit` itens)."""
    report = DownloadReport()
    try:
        provider = provider or get_provider()
    except ProviderNotConfiguredError:
        logger.error("mídia: provedor do WhatsApp sem adaptador; download suspenso")
        return report
    for _ in range(limit):
        with session_factory() as session:
            try:
                outcome = download_one(session, provider, now)
            except ProviderNotConfiguredError:
                logger.error("mídia: credencial do provedor ausente; download suspenso")
                break
        if outcome is None:
            break
        attr = {"retry": "retried"}.get(outcome, outcome)
        setattr(report, attr, getattr(report, attr) + 1)
    return report
