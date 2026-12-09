"""Tokens de envio do atalho do iPhone (05b, D41).

- O token aparece uma vez, na criação; o banco guarda só o HMAC.
- Só permite enviar um .zip para a fila de importação: não lê, não lista, não
  confirma associação e não apaga nada (as outras rotas exigem o login do painel).
- Vence em UPLOAD_TOKEN_DAYS; o painel avisa WARN_DAYS antes. Revogável a qualquer hora.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import hmac_digest
from app.domain.models import UploadToken

PREFIX = "sa_envio_"
WARN_DAYS = 15
MAX_DEVICE_NAME = 60


def _hash(raw: str) -> str:
    return hmac_digest(f"upload_token|{raw}")


def create(
    session: Session, device_name: str, now: datetime | None = None
) -> tuple[UploadToken, str]:
    now = now or datetime.now(UTC)
    name = " ".join(device_name.split())[:MAX_DEVICE_NAME]
    if not name:
        raise ValueError("Dê um nome ao aparelho.")
    raw = PREFIX + secrets.token_urlsafe(32)
    row = UploadToken(
        device_name=name,
        token_hash=_hash(raw),
        created_at=now,
        expires_at=now + timedelta(days=get_settings().UPLOAD_TOKEN_DAYS),
    )
    session.add(row)
    session.commit()
    return row, raw


def is_active(row: UploadToken, now: datetime) -> bool:
    return row.revoked_at is None and row.expires_at > now


def expiring_soon(row: UploadToken, now: datetime) -> bool:
    return is_active(row, now) and row.expires_at <= now + timedelta(days=WARN_DAYS)


def verify(session: Session, raw: str | None, now: datetime | None = None) -> UploadToken | None:
    """Token ativo correspondente, ou None (ausente, desconhecido, revogado ou vencido)."""
    now = now or datetime.now(UTC)
    if not raw or not raw.startswith(PREFIX) or len(raw) > 128:
        return None
    row = session.scalar(select(UploadToken).where(UploadToken.token_hash == _hash(raw)))
    if row is None or not is_active(row, now):
        return None
    return row


def revoke(session: Session, token_id: int, now: datetime | None = None) -> bool:
    row = session.get(UploadToken, token_id, with_for_update=True)
    if row is None or row.revoked_at is not None:
        return False
    row.revoked_at = now or datetime.now(UTC)
    session.commit()
    return True


class RateLimiter:
    """Envios por token na última hora. Em memória (um processo, zera ao reiniciar; D28)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def allow(self, token_id: int) -> bool:
        now = time.monotonic()
        limit = get_settings().UPLOAD_TOKEN_MAX_PER_HOUR
        with self._lock:
            hits = self._hits[token_id]
            while hits and hits[0] < now - 3600:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True


limiter = RateLimiter()
