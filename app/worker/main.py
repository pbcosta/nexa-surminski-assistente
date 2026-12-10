"""Worker agendado.

- heartbeat: confirma acesso ao banco (a cada PROCESS_INTERVAL_MINUTES);
- process_raw_events: normaliza os webhooks recebidos e baixa a mídia (a cada
  RAW_EVENTS_INTERVAL_SECONDS). SÓ com WHATSAPP_CLOUD_ENABLED=true (D40);
- process_media: classifica contatos, aplica a classificação à mídia, transcreve/lê a de clientes e
  leads e extrai o cadastro (a cada PROCESS_INTERVAL_MINUTES);
- purge_contacts: apaga pessoais vencidos e excluídos (a cada
  PURGE_CONTACTS_INTERVAL_SECONDS);
- import_chats: importa conversas exportadas e roda a cadeia só para os contatos
  importados (a cada IMPORT_INTERVAL_SECONDS);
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


def build_scheduler() -> BlockingScheduler:
    settings = get_settings()
    scheduler = BlockingScheduler(timezone="America/Sao_Paulo")
    scheduler.add_job(
        heartbeat,
        "interval",
        minutes=settings.PROCESS_INTERVAL_MINUTES,
        id="heartbeat",
        max_instances=1,
        coalesce=True,
    )
    if settings.WHATSAPP_CLOUD_ENABLED:
        # Inclui o prazo dos eventos brutos e o download da mídia da Meta.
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
    return scheduler


def main() -> None:
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    scheduler = build_scheduler()
    state = "enabled" if settings.WHATSAPP_CLOUD_ENABLED else "disabled"
    logger.info(
        f"worker iniciado: whatsapp_cloud={state}",
        extra={
            "whatsapp_cloud": state,
            "interval_minutes": settings.PROCESS_INTERVAL_MINUTES,
            "purge_hour": settings.RETENTION_PURGE_HOUR,
        },
    )
    heartbeat()
    if settings.WHATSAPP_CLOUD_ENABLED:
        process_raw_events()
    import_chats()
    scheduler.start()


if __name__ == "__main__":
    main()
