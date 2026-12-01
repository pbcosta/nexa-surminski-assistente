"""Worker agendado.

- heartbeat: confirma acesso ao banco (a cada PROCESS_INTERVAL_MINUTES);
- process_raw_events: normaliza os webhooks recebidos (a cada
  RAW_EVENTS_INTERVAL_SECONDS). Os jobs com IA entram nas próximas etapas.
"""

import logging

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import get_engine
from app.core.logging import configure_logging
from app.worker.jobs import process_raw_events

logger = logging.getLogger("app.worker")


def heartbeat() -> None:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        logger.info("worker: heartbeat ok")
    except Exception as exc:
        logger.error("worker: heartbeat falhou", extra={"error_type": type(exc).__name__})


def main() -> None:
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    scheduler = BlockingScheduler(timezone="America/Sao_Paulo")
    scheduler.add_job(
        heartbeat,
        "interval",
        minutes=settings.PROCESS_INTERVAL_MINUTES,
        id="heartbeat",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        process_raw_events,
        "interval",
        seconds=settings.RAW_EVENTS_INTERVAL_SECONDS,
        id="process_raw_events",
        max_instances=1,
        coalesce=True,
    )
    logger.info(
        "worker iniciado",
        extra={
            "interval_minutes": settings.PROCESS_INTERVAL_MINUTES,
            "raw_events_interval_seconds": settings.RAW_EVENTS_INTERVAL_SECONDS,
        },
    )
    heartbeat()
    process_raw_events()
    scheduler.start()


if __name__ == "__main__":
    main()
