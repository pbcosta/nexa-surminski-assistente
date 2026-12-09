"""Etapa 05b: API desligada, upload múltiplo, app instalável (PWA). Dados FICTÍCIOS."""

import logging
import tempfile
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.domain.models import (
    ChatImport,
    ChatImportStatus,
    Media,
    MediaStatus,
    Message,
    MessageDirection,
    MessageOrigin,
)
from app.main import create_app  # antes do caplog: a importação configura o logging
from app.services.media.download import download_pending
from app.worker import jobs
from app.worker.main import build_scheduler
from tests.export_helpers import (
    WA,
    add_contact,
    android_zip,
    ios_zip,
    make_zip,
)
from tests.media_helpers import FakeProvider

CLOUD_VARS = (
    "WHATSAPP_APP_SECRET",
    "WHATSAPP_VERIFY_TOKEN",
    "WHATSAPP_ACCESS_TOKEN",
    "WHATSAPP_PHONE_NUMBER_ID",
    "WABA_ID",
    "BSP_PROVIDER",
    "WHATSAPP_WEBHOOK_SECRET",
    "D360_API_KEY",
)


@pytest.fixture
def no_cloud_env(monkeypatch):
    for k in (*CLOUD_VARS, "WHATSAPP_CLOUD_ENABLED"):
        monkeypatch.delenv(k, raising=False)
    get_settings.cache_clear()


# ---------------------------------------------------------------- API desligada


def test_flag_desligada_por_padrao(no_cloud_env):
    assert Settings(_env_file=None).WHATSAPP_CLOUD_ENABLED is False


def test_app_sobe_sem_variaveis_do_whatsapp_e_webhook_responde_404(no_cloud_env, caplog):
    caplog.set_level(logging.INFO)
    app = create_app()
    assert "whatsapp_cloud=disabled" in caplog.text
    with TestClient(app) as c:
        assert c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe"}).status_code == 404
        assert c.post("/webhooks/whatsapp", content=b"{}").status_code == 404
        assert c.get("/painel/manifest.webmanifest").status_code == 200  # app de pé


def test_flag_ligada_registra_webhook(whatsapp_enabled):
    from tests.route_helpers import all_routes

    assert "/webhooks/whatsapp" in {p for p, _ in all_routes(whatsapp_enabled)}


def test_worker_nao_agenda_eventos_brutos(no_cloud_env):
    ids = {j.id for j in build_scheduler().get_jobs()}
    assert "process_raw_events" not in ids
    assert {"import_chats", "process_media", "purge_contacts", "purge_media"} <= ids


def test_worker_agenda_eventos_brutos_com_flag_ligada(monkeypatch):
    monkeypatch.setenv("WHATSAPP_CLOUD_ENABLED", "true")
    get_settings.cache_clear()
    assert "process_raw_events" in {j.id for j in build_scheduler().get_jobs()}


@pytest.mark.parametrize("job", ["process-raw", "download-media", "purge-raw-events"])
def test_jobs_da_api_recusados_com_flag_desligada(no_cloud_env, monkeypatch, capsys, job):
    called = []
    monkeypatch.setitem(jobs.JOBS, job, lambda: called.append(job))
    assert jobs.main([job]) == 2
    assert not called and "desligada" in capsys.readouterr().err


def test_import_chats_roda_a_cadeia_em_seguida(monkeypatch):
    from app.services.chat_import.service import ImportReport
    from app.services.pipeline import PipelineReport

    ordem = []
    monkeypatch.setattr(jobs, "get_sessionmaker", lambda: None)
    monkeypatch.setattr(jobs, "process_imports", lambda f: ordem.append("import") or ImportReport())
    monkeypatch.setattr(jobs, "run_requested", lambda f: ordem.append("cadeia") or PipelineReport())
    jobs.import_chats()
    assert ordem == ["import", "cadeia"]


@pytest.mark.db
def test_midia_de_export_nunca_vai_a_meta(session_factory):
    cid = add_contact(session_factory)
    with session_factory() as s:
        msg = Message(
            wamid="export:abc",
            contact_id=cid,
            direction=MessageDirection.IN,
            origin=MessageOrigin.EXPORT,
            type="audio",
            sent_at=datetime(2026, 3, 10, 12, tzinfo=UTC),
        )
        s.add(msg)
        s.add(Media(message=msg, status=MediaStatus.PENDING, wa_media_id="falso"))
        s.commit()
    provider = FakeProvider()
    download_pending(session_factory, provider=provider)
    assert provider.calls == []


# ---------------------------------------------------------------- upload múltiplo


def _no_tempfiles(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("arquivo temporário criado")

    for name in ("SpooledTemporaryFile", "NamedTemporaryFile", "TemporaryFile", "mkstemp"):
        monkeypatch.setattr(tempfile, name, boom)


def _plain_zips(media_dir) -> list:
    """Arquivos em disco que começam como zip em claro (PK\\x03\\x04)."""
    return [p for p in media_dir.rglob("*") if p.is_file() and p.read_bytes()[:4] == b"PK\x03\x04"]


@pytest.mark.db
def test_tres_zips_um_invalido(web, session_factory, media_dir, monkeypatch):
    add_contact(session_factory)
    _no_tempfiles(monkeypatch)
    grupo = make_zip(
        {
            "Conversa do WhatsApp com Grupo.txt": (
                '10/03/2026 09:00 - Ana criou o grupo "Família"\n10/03/2026 09:01 - Ana: oi\n'
            )
        }
    )
    results = [web.post("/painel/importar", content=z) for z in (android_zip(), grupo, ios_zip())]
    assert [r.status_code for r in results] == [201, 422, 201]
    assert "é de um grupo" in results[1].json()["erro"]
    ids = [r.json()["id"] for r in results if r.status_code == 201]
    estado = web.get("/painel/importar/estado", params={"ids": ",".join(map(str, ids))}).json()
    assert {e["id"] for e in estado} == set(ids)
    assert _plain_zips(media_dir) == []
    assert len(list((media_dir / "imports").iterdir())) == 2  # só os aceitos, cifrados


@pytest.mark.db
def test_mensagens_de_erro_em_portugues(web, session_factory, media_dir):
    data = make_zip({"Conversa do WhatsApp com X.txt": "31/31/2026 09:00 - X: oi\n"})
    erro = web.post("/painel/importar", content=data).json()["erro"]
    assert "Data em formato desconhecido" in erro


@pytest.mark.db
def test_arquivo_maior_que_o_limite(web, session_factory, monkeypatch, media_dir):
    monkeypatch.setenv("IMPORT_MAX_ZIP_MB", "1")
    get_settings.cache_clear()
    r = web.post("/painel/importar", content=b"x" * (1024 * 1024 + 10))
    assert r.status_code == 413 and "maior que o limite de 1 MB" in r.json()["erro"]
    assert list((media_dir / "imports").iterdir()) == []


@pytest.mark.db
def test_estado_mostra_etapas(web, session_factory, media_dir):
    add_contact(session_factory)
    iid = web.post("/painel/importar", content=android_zip()).json()["id"]
    from app.services.chat_import.service import process_imports
    from app.services.pipeline import run_requested

    assert web.get(f"/painel/importar/estado?ids={iid}").json()[0]["etapa"].startswith("Lido")
    process_imports(session_factory)
    first = web.get(f"/painel/importar/estado?ids={iid}").json()[0]
    assert first["etapa"] == "Importado" and first["resumo"] == "6 mensagens novas"
    run_requested(session_factory)
    assert web.get(f"/painel/importar/estado?ids={iid}").json()[0]["etapa"] == "Processado"
    assert web.get("/painel/importar/estado?ids=a,b").status_code == 422


# ---------------------------------------------------------------- Android: share target


@pytest.mark.db
def test_multipart_no_painel_e_recusado_415(web, session_factory, media_dir, monkeypatch):
    _no_tempfiles(monkeypatch)
    r = web.post("/painel/importar", files={"file": ("conversa.zip", android_zip())})
    assert r.status_code == 415
    assert not (media_dir / "imports").exists() or not list((media_dir / "imports").iterdir())


@pytest.mark.db
def test_compartilhar_sem_service_worker_nao_le_o_corpo(web, session_factory, monkeypatch):
    _no_tempfiles(monkeypatch)
    r = web.post(
        "/painel/compartilhar",
        files={"file": ("conversa.zip", android_zip())},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/painel/importar?compartilhado=falhou"
    assert "envie de novo" in web.get("/painel/importar?compartilhado=falhou").text


def test_manifesto_icones_e_service_worker_sao_publicos():
    from app.main import app

    with TestClient(app, base_url="https://painel.test") as c:
        m = c.get("/painel/manifest.webmanifest")
        assert m.status_code == 200 and m.headers["content-type"].startswith(
            "application/manifest+json"
        )
        data = m.json()
        assert data["name"] == "Assistente Surminski" and data["display"] == "standalone"
        share = data["share_target"]
        assert share["method"] == "POST" and share["enctype"] == "multipart/form-data"
        assert share["action"] == "/painel/compartilhar"
        assert "application/zip" in share["params"]["files"][0]["accept"]
        assert c.get("/painel/icones/icone-192.png").content[:4] == b"\x89PNG"
        assert c.get("/painel/icones/outro.png").status_code == 404
        sw = c.get("/painel/sw.js")
        assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
        # Nada de cache nem de armazenamento no aparelho.
        for proibido in ("caches.", "indexedDB", "localStorage", "cache.put"):
            assert proibido not in sw.text
        # O resto do painel continua fechado.
        assert c.get("/painel/importar").status_code == 401


@pytest.mark.db
def test_paginas_tem_manifesto_e_atalhos(web, session_factory):
    page = web.get("/painel/importar").text
    assert 'rel="manifest"' in page and "multiple" in page
    assert "Limites da exportação" in page
    assert web.get("/painel/importar/estado").json() == []


# ---------------------------------------------------------------- conversa não perdida


@pytest.mark.db
def test_falha_na_leitura_nao_deixa_importacao(web, session_factory, media_dir):
    r = web.post("/painel/importar", content=b"nao e zip")
    assert r.status_code == 422
    with session_factory() as s:
        assert s.scalar(select(ChatImport)) is None
    assert _plain_zips(media_dir) == []


@pytest.mark.db
def test_contato_bloqueado_recusa_e_apaga(web, session_factory, media_dir):
    add_contact(session_factory, wa=WA, excluded=True)
    r = web.post("/painel/importar", content=android_zip())
    assert r.status_code == 422 and "lista de exclusão" in r.json()["erro"]
    assert list((media_dir / "imports").iterdir()) == []
    with session_factory() as s:
        assert (
            s.scalar(select(ChatImport).where(ChatImport.status == ChatImportStatus.DONE)) is None
        )
