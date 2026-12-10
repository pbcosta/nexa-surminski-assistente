"""Jobs do worker sob demanda (sem banco: as funções de serviço são simuladas)."""

from app.services.classification.service import ClassifyReport
from app.services.media.download import DownloadReport
from app.services.media.processor import ProcessReport
from app.services.whatsapp.ingest import QueueReport
from app.worker import jobs


def test_jobs_disponiveis():
    assert set(jobs.JOBS) == {
        "process-raw",
        "download-media",
        "process-media",
        "process-imports",
        "run-pipeline",
        "extract-registrations",
        "update-case-files",
        "purge-media",
        "classify-contacts",
        "purge-contacts",
        "purge-raw-events",
    }


def test_uso_invalido(capsys):
    assert jobs.main([]) == 2
    assert jobs.main(["nao-existe"]) == 2
    assert "process-media" in capsys.readouterr().err


def test_process_raw_baixa_midia_em_seguida(monkeypatch):
    ordem = []
    monkeypatch.setattr(jobs, "get_sessionmaker", lambda: None)
    monkeypatch.setattr(jobs, "process_pending", lambda f: ordem.append("raw") or QueueReport())
    monkeypatch.setattr(
        jobs, "download_pending", lambda f: ordem.append("download") or DownloadReport()
    )
    monkeypatch.setattr(jobs, "purge_raw_events", lambda f: ordem.append("prazo") or 0)
    jobs.process_raw_events()
    assert ordem == ["raw", "prazo", "download"]


def test_process_media_aplica_classificacao_antes(monkeypatch):
    ordem = []
    monkeypatch.setattr(jobs, "get_sessionmaker", lambda: None)
    monkeypatch.setattr(
        jobs, "classify_pending", lambda f: ordem.append("classify") or ClassifyReport()
    )
    monkeypatch.setattr(jobs, "sync_media_with_classification", lambda f: ordem.append("sync"))
    monkeypatch.setattr(jobs, "process_ready", lambda f: ordem.append("proc") or ProcessReport())
    jobs.process_media()
    assert ordem == ["classify", "sync", "proc"]


def test_erros_nao_derrubam_o_worker(monkeypatch):
    def quebra(*a, **k):
        raise RuntimeError("falha fictícia")

    monkeypatch.setattr(jobs, "get_sessionmaker", lambda: None)
    for name in (
        "download_pending",
        "sync_media_with_classification",
        "purge_raw_media",
        "classify_pending",
        "purge_due_contacts",
        "purge_raw_events",
    ):
        monkeypatch.setattr(jobs, name, quebra)
    assert jobs.download_media() == DownloadReport()
    assert jobs.process_media() == ProcessReport()
    assert jobs.purge_media() == 0 and jobs.purge_contacts() == 0 and jobs.purge_raw() == 0
