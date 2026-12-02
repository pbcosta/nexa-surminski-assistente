"""Retenção da mídia bruta (`RETENTION_RAW_MEDIA_DAYS`), decisão D21.

- Conta a partir de `processed_at` (fim do processamento: sucesso, falha
  definitiva ou tipo ignorado). Mídia ainda não processada nunca é apagada aqui,
  inclusive a que aguarda classificação.
- Apaga só o arquivo cifrado. Transcrição, texto lido e descrição ficam.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.models import Media, MediaStatus
from app.services.media.policy import delete_files

logger = logging.getLogger(__name__)

RETAINABLE = (MediaStatus.PROCESSED, MediaStatus.FAILED, MediaStatus.SKIPPED)
_BATCH = 200


def purge_raw_media(session_factory: Callable[[], Session], now: datetime | None = None) -> int:
    """Apaga os arquivos vencidos. Devolve quantas mídias foram expurgadas."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=get_settings().RETENTION_RAW_MEDIA_DAYS)
    total = 0
    with session_factory() as session:
        while True:
            rows = session.scalars(
                select(Media)
                .where(
                    Media.status.in_(RETAINABLE),
                    Media.processed_at.is_not(None),
                    Media.processed_at <= cutoff,
                )
                .order_by(Media.id)
                .limit(_BATCH)
                .with_for_update(skip_locked=True)
            ).all()
            paths = []
            for media in rows:
                paths.append(media.storage_path)
                media.storage_path = None
                media.status = MediaStatus.PURGED
                media.purged_at = now
            session.commit()
            delete_files(paths)
            total += len(rows)
            if len(rows) < _BATCH:
                break
    if total:
        logger.info("mídia: retenção aplicada", extra={"n_purged": total})
    return total
