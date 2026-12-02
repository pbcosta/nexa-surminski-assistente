"""Worker agendado.

- heartbeat: confirma acesso ao banco (a cada PROCESS_INTERVAL_MINUTES);
- process_raw_events: normaliza os webhooks recebidos e baixa a mídia (a cada
  RAW_EVENTS_INTERVAL_SECONDS);
- process_media: classifica contatos, aplica a classificação à mídia e transcreve/lê a de clientes e
  leads (a cada PROCESS_INTERVAL_MINUTES);
- purge_contacts: apaga pessoais vencidos e excluídos (a cada
  PURGE_CONTACTS_INTERVAL_SECONDS);
- import_chats: importa conversas exportadas (a cada IMPORT_INTERVAL_SECONDS);
- purge_media: retenção dos arquivos brutos (diário, RETENTION_PURGE_HOUR).
"""

import logging

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import get_engine
from app.core.logging import configure_logging
from app.worker.jobs import (
    import_chats,
    process_media,
    process_raw_events,
    purge_contacts,
    purge_media,
)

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
    scheduler.add_job(
        process_media,
        "interval",
        minutes=settings.PROCESS_INTERVAL_MINUTES,
        id="process_media",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        import_chats,
        "interval",
        seconds=settings.IMPORT_INTERVAL_SECONDS,
        id="import_chats",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        purge_contacts,
        "interval",
        seconds=settings.PURGE_CONTACTS_INTERVAL_SECONDS,
        id="purge_contacts",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        purge_media,
        "cron",
        hour=settings.RETENTION_PURGE_HOUR,
        minute=0,
        id="purge_media",
        max_instances=1,
        coalesce=True,
    )
    logger.info(
        "worker iniciado",
        extra={
            "interval_minutes": settings.PROCESS_INTERVAL_MINUTES,
            "raw_events_interval_seconds": settings.RAW_EVENTS_INTERVAL_SECONDS,
            "purge_hour": settings.RETENTION_PURGE_HOUR,
        },
    )
    heartbeat()
    process_raw_events()
    scheduler.start()


if __name__ == "__main__":
    main()
