"""Jobs do worker.

Uso sob demanda (console do servidor):
    python -m app.worker.jobs process-raw      # webhooks → mensagens + download (API ligada)
    python -m app.worker.jobs download-media   # só o download da Meta (API ligada)
    python -m app.worker.jobs process-media    # classificação aplicada + transcrição/leitura
    python -m app.worker.jobs classify-contacts  # só a classificação de contatos
    python -m app.worker.jobs purge-contacts     # apaga pessoais vencidos e excluídos
    python -m app.worker.jobs purge-raw-events   # prazo do payload dos eventos brutos (API ligada)
    python -m app.worker.jobs process-imports  # conversas exportadas + cadeia pós-importação
    python -m app.worker.jobs run-pipeline     # só a cadeia dos contatos pendentes (05b)
    python -m app.worker.jobs extract-registrations  # cadastro de clientes e leads (06)
    python -m app.worker.jobs update-case-files      # registro diário e ficha do caso (07)
    python -m app.worker.jobs purge-media      # retenção dos arquivos brutos
"""

import logging
import sys

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.logging import configure_logging
from app.services.case_files.service import CaseFilesReport, update_pending
from app.services.chat_import.service import ImportReport, process_imports
from app.services.classification.purge import purge_due_contacts
from app.services.classification.service import ClassifyReport, classify_pending
from app.services.media.download import DownloadReport, download_pending
from app.services.media.gating import sync_media_with_classification
from app.services.media.processor import ProcessReport, process_ready
from app.services.media.retention import purge_raw_media
from app.services.pipeline import PipelineReport, run_requested
from app.services.registration.service import ExtractReport, extract_pending
from app.services.whatsapp.ingest import QueueReport, process_pending
from app.services.whatsapp.raw_retention import purge_raw_events

logger = logging.getLogger("app.worker")


def process_raw_events() -> QueueReport:
    """Normaliza os webhooks pendentes (sem IA) e baixa a mídia logo em seguida."""
    try:
        report = process_pending(get_sessionmaker())
    except Exception as exc:
        logger.error("worker: fila de eventos falhou", extra={"error_type": type(exc).__name__})
        report = QueueReport()
    if report.processed or report.retried or report.failed:
        logger.info(
            "worker: fila de eventos",
            extra={
                "n_processed": report.processed,
                "n_retried": report.retried,
                "n_failed": report.failed,
            },
        )
    purge_raw()
    download_media()  # a URL da Meta expira: baixar logo
    return report


def download_media() -> DownloadReport:
    try:
        report = download_pending(get_sessionmaker())
    except Exception as exc:
        logger.error("worker: download de mídia falhou", extra={"error_type": type(exc).__name__})
        return DownloadReport()
    if any(vars(report).values()):
        logger.info(
            "worker: download de mídia", extra={f"n_{k}": v for k, v in vars(report).items()}
        )
    return report


def process_media() -> ProcessReport:
    """Classifica contatos, aplica a classe à mídia e lê a de clientes e leads."""
    classify_contacts()  # antes: libera ou bloqueia a mídia já neste ciclo
    factory = get_sessionmaker()
    try:
        sync_media_with_classification(factory)
        report = process_ready(factory)
    except Exception as exc:
        logger.error(
            "worker: processamento de mídia falhou", extra={"error_type": type(exc).__name__}
        )
        return ProcessReport()
    if any(vars(report).values()):
        logger.info(
            "worker: processamento de mídia",
            extra={f"n_{k}": int(v) for k, v in vars(report).items()},
        )
    extract_registrations()  # depois da mídia: transcrições e documentos já lidos
    update_case_files()  # depois do cadastro: registro diário e ficha do caso
    return report


def extract_registrations() -> ExtractReport:
    """Varredura do cadastro (rede de segurança da cadeia pós-importação)."""
    try:
        report = extract_pending(get_sessionmaker())
    except Exception as exc:
        logger.error("worker: cadastro falhou", extra={"error_type": type(exc).__name__})
        return ExtractReport()
    if report.contacts:
        logger.info(
            "worker: cadastro",
            extra={f"n_{k}": v for k, v in vars(report).items() if isinstance(v, int)},
        )
    return report


def update_case_files() -> CaseFilesReport:
    """Varredura do registro diário e da ficha (continua os dias antigos pendentes)."""
    try:
        report = update_pending(get_sessionmaker())
    except Exception as exc:
        logger.error("worker: ficha/registro falhou", extra={"error_type": type(exc).__name__})
        return CaseFilesReport()
    if report.contacts or report.paused:
        logger.info(
            "worker: ficha e registro diário",
            extra={f"n_{k}": int(v) for k, v in vars(report).items()},
        )
    return report


def import_chats() -> ImportReport:
    """Importa as conversas exportadas na fila, limpa as esquecidas e, logo em seguida,
    roda a cadeia só para os contatos importados (05b)."""
    try:
        report = process_imports(get_sessionmaker())
    except Exception as exc:
        logger.error(
            "worker: importação de conversas falhou", extra={"error_type": type(exc).__name__}
        )
        report = ImportReport()
    if any(vars(report).values()):
        logger.info(
            "worker: importação de conversas",
            extra={f"n_{k}": v for k, v in vars(report).items()},
        )
    run_pipeline()
    return report


def run_pipeline() -> PipelineReport:
    try:
        report = run_requested(get_sessionmaker())
    except Exception as exc:
        logger.error(
            "worker: cadeia pós-importação falhou", extra={"error_type": type(exc).__name__}
        )
        return PipelineReport()
    if report.contacts:
        logger.info(
            "worker: cadeia pós-importação", extra={f"n_{k}": v for k, v in vars(report).items()}
        )
    return report


def classify_contacts() -> ClassifyReport:
    try:
        report = classify_pending(get_sessionmaker())
    except Exception as exc:
        logger.error("worker: classificação falhou", extra={"error_type": type(exc).__name__})
        return ClassifyReport()
    if any(vars(report).values()):
        logger.info("worker: classificação", extra={f"n_{k}": v for k, v in vars(report).items()})
    return report


def purge_contacts() -> int:
    """Apaga o conteúdo de pessoais (carência vencida) e excluídos. Sem IA."""
    try:
        return purge_due_contacts(get_sessionmaker())
    except Exception as exc:
        logger.error("worker: expurgo falhou", extra={"error_type": type(exc).__name__})
        return 0


def purge_raw() -> int:
    try:
        return purge_raw_events(get_sessionmaker())
    except Exception as exc:
        logger.error(
            "worker: prazo dos eventos brutos falhou", extra={"error_type": type(exc).__name__}
        )
        return 0


def purge_media() -> int:
    try:
        return purge_raw_media(get_sessionmaker())
    except Exception as exc:
        logger.error("worker: retenção de mídia falhou", extra={"error_type": type(exc).__name__})
        return 0


JOBS = {
    "process-raw": process_raw_events,
    "download-media": download_media,
    "process-media": process_media,
    "process-imports": import_chats,
    "run-pipeline": run_pipeline,
    "extract-registrations": extract_registrations,
    "update-case-files": update_case_files,
    "purge-media": purge_media,
    "classify-contacts": classify_contacts,
    "purge-contacts": purge_contacts,
    "purge-raw-events": purge_raw,
}
# Só fazem sentido com a WhatsApp Cloud API ligada (D40).
CLOUD_JOBS = frozenset({"process-raw", "download-media", "purge-raw-events"})


def main(argv: list[str]) -> int:
    configure_logging(get_settings().LOG_LEVEL)
    if len(argv) != 1 or argv[0] not in JOBS:
        print(f"uso: python -m app.worker.jobs {{{'|'.join(JOBS)}}}", file=sys.stderr)
        return 2
    if argv[0] in CLOUD_JOBS and not get_settings().WHATSAPP_CLOUD_ENABLED:
        print(
            f"{argv[0]}: a WhatsApp Cloud API está desligada (WHATSAPP_CLOUD_ENABLED=false).",
            file=sys.stderr,
        )
        return 2
    JOBS[argv[0]]()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
