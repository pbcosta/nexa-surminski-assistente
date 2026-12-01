"""Jobs do worker.

Uso sob demanda (console do servidor):
    python -m app.worker.jobs process-raw
"""

import logging
import sys

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.logging import configure_logging
from app.services.whatsapp.ingest import QueueReport, process_pending

logger = logging.getLogger("app.worker")


def process_raw_events() -> QueueReport:
    """Normaliza os webhooks pendentes em mensagens e contatos (sem IA)."""
    try:
        report = process_pending(get_sessionmaker())
    except Exception as exc:
        logger.error("worker: fila de eventos falhou", extra={"error_type": type(exc).__name__})
        return QueueReport()
    if report.processed or report.retried or report.failed:
        logger.info(
            "worker: fila de eventos",
            extra={
                "n_processed": report.processed,
                "n_retried": report.retried,
                "n_failed": report.failed,
            },
        )
    return report


JOBS = {"process-raw": process_raw_events}


def main(argv: list[str]) -> int:
    configure_logging(get_settings().LOG_LEVEL)
    if len(argv) != 1 or argv[0] not in JOBS:
        print(f"uso: python -m app.worker.jobs {{{'|'.join(JOBS)}}}", file=sys.stderr)
        return 2
    JOBS[argv[0]]()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
