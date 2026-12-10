"""Teto diário GLOBAL de gasto com IA (decisão da usuária, D56).

- Soma o custo estimado (`usage_logs.cost_usd`) de TODAS as chamadas do dia, no fuso
  de São Paulo: transcrição, leitura, classificação, cadastro, resumos.
- Atingido o teto (`LLM_DAILY_BUDGET_USD`), só a fila de resumos (registro diário e
  ficha) pausa até o dia seguinte. As outras etapas seguem: sem elas a advogada não vê
  a conversa importada.
- No primeiro estouro do dia: alerta técnico no painel (um por dia) e e-mail para a
  NEXA (`app.core.mailer`), com valores e data, sem nomes nem conteúdo.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core import mailer
from app.core.config import get_settings
from app.domain.models import SystemAlert, UsageLog

logger = logging.getLogger(__name__)
SessionFactory = Callable[[], Session]
TZ = ZoneInfo("America/Sao_Paulo")
CODE_PREFIX = "llm_budget:"


def day_start(now: datetime) -> datetime:
    local = now.astimezone(TZ)
    return datetime.combine(local.date(), time(0), tzinfo=TZ).astimezone(UTC)


def spent_today(session: Session, now: datetime) -> float:
    total = session.scalar(
        select(func.coalesce(func.sum(UsageLog.cost_usd), 0)).where(
            UsageLog.created_at >= day_start(now)
        )
    )
    return float(total or 0)


def _open_alert(session: Session, code: str, message: str) -> bool:
    """True se o alerta foi aberto agora (primeiro estouro do dia)."""
    row = session.execute(
        pg_insert(SystemAlert)
        .values(code=code, kind="technical", message_pt=message)
        .on_conflict_do_nothing(
            index_elements=["code"], index_where=SystemAlert.resolved_at.is_(None)
        )
        .returning(SystemAlert.id)
    ).first()
    return row is not None


def allows(factory: SessionFactory, now: datetime | None = None) -> bool:
    """False quando o teto do dia foi atingido (a fila de resumos pausa)."""
    now = now or datetime.now(UTC)
    limit = get_settings().LLM_DAILY_BUDGET_USD
    code = f"{CODE_PREFIX}{now.astimezone(TZ):%Y-%m-%d}"
    with factory() as session:
        spent = spent_today(session, now)
        if spent < limit:
            # Dia novo: fecha o alerta de dias anteriores.
            session.execute(
                update(SystemAlert)
                .where(
                    SystemAlert.code.startswith(CODE_PREFIX),
                    SystemAlert.code != code,
                    SystemAlert.resolved_at.is_(None),
                )
                .values(resolved_at=now)
            )
            session.commit()
            return True
        local = now.astimezone(TZ)
        message = (
            f"Teto diário de gasto com IA atingido em {local:%d/%m/%Y} "
            f"(US$ {spent:.2f} de US$ {limit:.2f}). Os resumos de conversa voltam amanhã."
        )
        first = _open_alert(session, code, message)
        session.commit()
    if first:
        logger.warning(
            "teto diário de IA atingido: resumos pausados",
            extra={"spent_usd": round(spent, 4), "limit_usd": limit},
        )
        mailer.send_alert(
            "Teto diário de gasto com IA atingido",
            f"{message}\n\nA fila de registros diários e fichas de caso foi pausada até "
            "00:00 (horário de Brasília). Transcrição, leitura e cadastro continuam.\n"
            "Para mudar o teto, ajuste LLM_DAILY_BUDGET_USD e recrie o worker.\n",
        )
    return False
