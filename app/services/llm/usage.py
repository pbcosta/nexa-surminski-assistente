"""Registro de uso das APIs de IA (tabela `usage_logs`), sem conteúdo.

O registro é gravado numa sessão própria: mesmo que o processamento da mídia
falhe e faça rollback, o custo da chamada fica registrado.

Etapa 07: cada linha guarda o custo estimado (`LLM_PRICES_USD`), usado pelo teto
diário de gasto (`app.services.case_files.budget`), e o contato e a importação
atendidos (só IDs).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.models import UsageLog

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], Session]


@dataclass
class UsageRecord:
    """Preenchido pelo chamador dentro do bloco `track_usage`."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    audio_seconds: float | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None

    def add_cache(self, read: int | None, write: int | None) -> None:
        if read:
            self.cache_read_tokens = (self.cache_read_tokens or 0) + read
        if write:
            self.cache_write_tokens = (self.cache_write_tokens or 0) + write

    def add_tokens(self, input_tokens: int | None, output_tokens: int | None) -> None:
        if input_tokens is not None:
            self.input_tokens = (self.input_tokens or 0) + input_tokens
        if output_tokens is not None:
            self.output_tokens = (self.output_tokens or 0) + output_tokens


@contextmanager
def track_usage(
    session_factory: SessionFactory | None,
    *,
    service: str,
    provider: str,
    model: str,
    media_id: int | None,
    contact_id: int | None = None,
    chat_import_id: int | None = None,
) -> Iterator[UsageRecord]:
    """Mede a chamada e grava um `UsageLog` ao sair (sucesso ou erro)."""
    record = UsageRecord()
    started = time.monotonic()
    error: BaseException | None = None
    try:
        yield record
    except BaseException as exc:
        error = exc
        raise
    finally:
        if session_factory is not None:
            _save(
                session_factory,
                record,
                service,
                provider,
                model,
                (media_id, contact_id, chat_import_id),
                started,
                error,
            )


def estimate_cost(model: str, record: UsageRecord) -> float | None:
    """Custo estimado em US$ pela tabela `LLM_PRICES_USD`. Modelo sem preço: None
    (o teto diário avisa no log; ver `budget`)."""
    prices = get_settings().LLM_PRICES_USD.get(model)
    if prices is None:
        return None
    if "per_minute" in prices and record.audio_seconds:
        # Cobrado pela duração do áudio (gpt-transcribe, D59), mesmo que a resposta
        # traga tokens.
        return record.audio_seconds / 60 * prices["per_minute"]
    return (
        (record.input_tokens or 0) * prices.get("input", 0)
        + (record.output_tokens or 0) * prices.get("output", 0)
        + (record.cache_read_tokens or 0) * prices.get("cache_read", prices.get("input", 0))
        + (record.cache_write_tokens or 0) * prices.get("cache_write", prices.get("input", 0))
    ) / 1_000_000


def _save(
    session_factory: SessionFactory,
    record: UsageRecord,
    service: str,
    provider: str,
    model: str,
    ids: tuple[int | None, int | None, int | None],
    started: float,
    error: BaseException | None,
) -> None:
    media_id, contact_id, chat_import_id = ids
    cost = estimate_cost(model, record)
    if cost is None:
        logger.warning("modelo sem preço em LLM_PRICES_USD", extra={"model": model[:64]})
    try:
        with session_factory() as session:
            session.add(
                UsageLog(
                    service=service,
                    provider=provider,
                    model=model[:64],
                    media_id=media_id,
                    contact_id=contact_id,
                    chat_import_id=chat_import_id,
                    input_tokens=record.input_tokens,
                    output_tokens=record.output_tokens,
                    cache_read_tokens=record.cache_read_tokens,
                    cache_write_tokens=record.cache_write_tokens,
                    cost_usd=cost,
                    audio_seconds=record.audio_seconds,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    success=error is None,
                    error_type=type(error).__name__[:64] if error is not None else None,
                )
            )
            session.commit()
    except Exception as exc:  # o registro de custo nunca derruba o processamento
        logger.warning(
            "falha ao gravar uso de IA",
            extra={"media_id": media_id, "error_type": type(exc).__name__},
        )
