"""Processamento da mídia baixada (só de contatos cliente/lead, D20).

Roteamento:
- áudio/voz → transcrição;
- PDF → texto local ou visão (`documents.read_pdf`);
- imagem (inclusive enviada como documento) → tipo + texto (`documents.read_image`);
- vídeo e outros (docx, planilhas etc.) → `skipped`: o arquivo fica guardado
  (cifrado, até a retenção), sem texto (D23).

Falhas: até `MEDIA_MAX_ATTEMPTS` tentativas com recuo (2, 4, 8... min) e depois
`failed` com alerta técnico. Erro que não muda numa nova tentativa (arquivo
ilegível, recusa do modelo) falha de imediato. Credencial ou ffmpeg ausente
interrompe o ciclo sem gastar tentativa.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import not_, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.models import Contact, Media, MediaStatus, Message
from app.services.llm.client import LLMConfigError, LLMRefusalError
from app.services.media import storage
from app.services.media.documents import (
    DocumentReadError,
    read_image,
    read_pdf,
)
from app.services.media.images import ImageReadError
from app.services.media.policy import (
    delete_files,
    in_grace_sql,
    is_blocked,
    is_processable,
    is_purge_due,
    purge_media_row,
)
from app.services.transcription.audio import TranscriptionConfigError, base_mime, transcribe
from app.services.whatsapp.ingest import create_alert

logger = logging.getLogger(__name__)

PERMANENT_ERRORS = (DocumentReadError, ImageReadError, LLMRefusalError)
CONFIG_ERRORS = (LLMConfigError, TranscriptionConfigError)


class ProcessingSuspendedError(RuntimeError):
    """Configuração ausente (chave de API, ffmpeg): o ciclo para sem gastar tentativa."""


@dataclass
class ProcessReport:
    processed: int = 0
    skipped: int = 0
    retried: int = 0
    failed: int = 0
    held: int = 0
    returned: int = 0  # contato deixou de ser cliente/lead: volta a aguardar
    purged: int = 0
    suspended: bool = False


def media_kind(media: Media, message_type: str) -> str | None:
    mime = base_mime(media.mime_type)
    if message_type == "video" or mime.startswith("video/"):
        return None  # vídeo só é guardado (D23)
    if message_type in ("audio", "voice") or mime.startswith("audio/"):
        return "audio"
    if mime == "application/pdf":
        return "pdf"
    if message_type == "image" or mime.startswith("image/"):
        return "image"
    return None


def _claim_next(session: Session, now: datetime, contact_id: int | None = None) -> Media | None:
    # FOR NO KEY UPDATE (key_share=True): o UsageLog, gravado em outra sessão durante
    # a chamada de IA, referencia esta linha (FK) e não pode ficar bloqueado.
    return session.scalar(
        select(Media)
        .join(Message, Media.message_id == Message.id)
        .join(Contact, Message.contact_id == Contact.id)
        .where(
            not_(in_grace_sql(now)),  # carência: nem processa, nem apaga
            Media.status == MediaStatus.DOWNLOADED,
            Media.attempts < get_settings().MEDIA_MAX_ATTEMPTS,
            or_(Media.next_attempt_at.is_(None), Media.next_attempt_at <= now),
            *([Message.contact_id == contact_id] if contact_id is not None else []),
        )
        .order_by(Media.id)
        .limit(1)
        .with_for_update(of=Media, skip_locked=True, key_share=True)
    )


def _run(media: Media, kind: str, session_factory: Callable[[], Session] | None) -> None:
    data = storage.read_decrypted(media.storage_path or "")
    if kind == "audio":
        result = transcribe(
            data, media.mime_type, media_id=media.id, session_factory=session_factory
        )
        media.extracted_text = result.text
        media.duration_seconds = result.duration_seconds
    elif kind == "pdf":
        media.extracted_text = read_pdf(
            data, media_id=media.id, session_factory=session_factory
        ).text
    elif kind == "image":
        result = read_image(data, media_id=media.id, session_factory=session_factory)
        media.doc_description = result.description
        media.extracted_text = result.text


def _fail(session: Session, media: Media, exc: Exception, now: datetime) -> str:
    media.attempts += 1
    media.last_error_type = type(exc).__name__[:64]
    permanent = isinstance(exc, PERMANENT_ERRORS)
    if permanent or media.attempts >= get_settings().MEDIA_MAX_ATTEMPTS:
        media.status = MediaStatus.FAILED
        media.next_attempt_at = None
        media.processed_at = now
        create_alert(
            session,
            code=f"media_processing_failed:{media.id}",
            kind="technical",
            message_pt=(
                "Uma mídia não pôde ser transcrita ou lida. O arquivo original continua "
                "disponível até o prazo de retenção."
            ),
        )
        return "failed"
    media.next_attempt_at = now + timedelta(minutes=2**media.attempts)
    return "retry"


def process_one(
    session: Session,
    session_factory: Callable[[], Session] | None = None,
    now: datetime | None = None,
    contact_id: int | None = None,
) -> str | None:
    """Processa um item da fila. Devolve o resultado ou None (fila vazia)."""
    now = now or datetime.now(UTC)
    media = _claim_next(session, now, contact_id)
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
        return "purged"
    if not is_processable(contact):
        media.status = MediaStatus.AWAITING_CLASSIFICATION
        session.commit()
        return "returned"

    kind = media_kind(media, message.type)
    if kind is None:
        media.status = MediaStatus.SKIPPED
        media.processed_at = now
        session.commit()
        logger.info("mídia: tipo sem leitor", extra={"media_id": media_id})
        return "skipped"

    try:
        _run(media, kind, session_factory)
    except CONFIG_ERRORS as exc:
        session.rollback()
        raise ProcessingSuspendedError(type(exc).__name__) from None
    except Exception as exc:
        outcome = _fail(session, media, exc, now)
        session.commit()
        logger.warning(
            "mídia: processamento com erro",
            extra={
                "media_id": media_id,
                "kind": kind,
                "error_type": type(exc).__name__,
                "attempts": media.attempts,
                "outcome": outcome,
            },
        )
        return outcome

    media.status = MediaStatus.PROCESSED
    media.processed_at = now
    media.attempts = 0
    media.next_attempt_at = None
    media.last_error_type = None
    session.commit()
    logger.info("mídia: processada", extra={"media_id": media_id, "kind": kind})
    return "processed"


def process_ready(
    session_factory: Callable[[], Session],
    limit: int = 100,
    now: datetime | None = None,
    contact_id: int | None = None,
) -> ProcessReport:
    """Processa a fila (até `limit` itens), uma transação por item. `contact_id` restringe."""
    report = ProcessReport()
    for _ in range(limit):
        with session_factory() as session:
            try:
                outcome = process_one(session, session_factory, now, contact_id)
            except ProcessingSuspendedError as exc:
                logger.error(
                    "mídia: processamento suspenso por configuração ausente",
                    extra={"error_type": str(exc)},
                )
                report.suspended = True
                break
        if outcome is None:
            break
        attr = {"retry": "retried"}.get(outcome, outcome)
        setattr(report, attr, getattr(report, attr) + 1)
    return report
