"""Liberação e apagamento da mídia conforme a classificação do contato (D20).

`sync_media_with_classification` é uma varredura idempotente, rodada pelo worker
antes de cada ciclo de processamento. Assim, a etapa 05 (classificação) e o
painel (etapa 11) só precisam mudar `Contact.classification` / `Contact.excluded`:
- `awaiting_classification` de contato cliente/lead → `downloaded` (entra na fila);
- mídia de contato pessoal/excluído → arquivo e textos apagados, `purged`;
- mídia de mensagem apagada (D16) → idem.

`release_for_contact` e `purge_for_contact` fazem o mesmo para um contato só,
para efeito imediato após a decisão da advogada.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.domain.models import Contact, ContactClassification, Media, MediaStatus, Message
from app.services.media.policy import PROCESSABLE, delete_files, purge_media_row

logger = logging.getLogger(__name__)

# Tudo que ainda tem arquivo ou texto a apagar.
_PURGEABLE = (
    MediaStatus.PENDING,
    MediaStatus.UNAVAILABLE,
    MediaStatus.AWAITING_CLASSIFICATION,
    MediaStatus.DOWNLOADED,
    MediaStatus.PROCESSED,
    MediaStatus.FAILED,
    MediaStatus.SKIPPED,
)
_BLOCKED = or_(Contact.excluded.is_(True), Contact.classification == ContactClassification.PERSONAL)
# Mensagem apagada pelo cliente ou pela advogada: a mídia também sai (D16).
_DELETED = Message.deleted_at.is_not(None)
_PROCESSABLE = and_(Contact.excluded.is_(False), Contact.classification.in_(PROCESSABLE))
_BATCH = 200


@dataclass
class GatingReport:
    released: int = 0
    purged: int = 0


def _media_query(*conditions):
    return (
        select(Media)
        .join(Message, Media.message_id == Message.id)
        .join(Contact, Message.contact_id == Contact.id)
        .where(*conditions)
        .order_by(Media.id)
        .limit(_BATCH)
        .with_for_update(of=Media, skip_locked=True)
    )


def _release(session: Session, *conditions) -> int:
    total = 0
    while True:
        rows = session.scalars(
            _media_query(Media.status == MediaStatus.AWAITING_CLASSIFICATION, *conditions)
        ).all()
        for media in rows:
            media.status = MediaStatus.DOWNLOADED
            media.attempts = 0
            media.next_attempt_at = None
        session.commit()
        total += len(rows)
        if len(rows) < _BATCH:
            return total


def _purge(session: Session, now: datetime, *conditions) -> int:
    total = 0
    while True:
        rows = session.scalars(_media_query(Media.status.in_(_PURGEABLE), *conditions)).all()
        paths = [purge_media_row(m, now) for m in rows]
        session.commit()
        delete_files(paths)
        total += len(rows)
        if len(rows) < _BATCH:
            return total


def sync_media_with_classification(
    session_factory: Callable[[], Session], now: datetime | None = None
) -> GatingReport:
    now = now or datetime.now(UTC)
    with session_factory() as session:
        purged = _purge(session, now, or_(_BLOCKED, _DELETED))
        released = _release(session, _PROCESSABLE)
    report = GatingReport(released=released, purged=purged)
    if released or purged:
        logger.info(
            "mídia: classificação aplicada",
            extra={"n_released": released, "n_purged": purged},
        )
    return report


def release_for_contact(session_factory: Callable[[], Session], contact_id: int) -> int:
    """Libera para processamento a mídia aguardando de um contato cliente/lead."""
    with session_factory() as session:
        return _release(session, Contact.id == contact_id, _PROCESSABLE)


def purge_for_contact(
    session_factory: Callable[[], Session], contact_id: int, now: datetime | None = None
) -> int:
    """Apaga a mídia de um contato pessoal/excluído (arquivo e textos)."""
    now = now or datetime.now(UTC)
    with session_factory() as session:
        return _purge(session, now, Contact.id == contact_id, _BLOCKED)
