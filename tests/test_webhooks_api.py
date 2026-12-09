"""Rotas do webhook: verificação, autenticação por provedor, gravação idempotente."""

import json
import logging
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.crypto import decrypt_text
from app.core.db import get_session
from app.domain.models import RawEvent
from scripts.simulate_webhook import dumps, scenarios, sign_meta
from tests.route_helpers import all_routes

APP_SECRET = "segredo-de-app-ficticio"
HOOK_SECRET = "w" * 48
VERIFY = "verificacao-ficticia"
URL = "/webhooks/whatsapp"
FIXTURES = Path(__file__).parent / "fixtures" / "webhooks"


@pytest.fixture
def meta_env(monkeypatch):
    monkeypatch.setenv("BSP_PROVIDER", "meta_direct")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", APP_SECRET)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", VERIFY)


@pytest.fixture
def d360_env(monkeypatch):
    monkeypatch.setenv("BSP_PROVIDER", "360dialog")
    monkeypatch.setenv("WHATSAPP_WEBHOOK_SECRET", HOOK_SECRET)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "")


@pytest.fixture
def app(whatsapp_enabled):
    return whatsapp_enabled


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def db_client(session_factory, client, app):
    def _session():
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    return client


def body_of(name: str) -> bytes:
    return dumps(scenarios()[name])


def meta_headers(body: bytes) -> dict[str, str]:
    return {"X-Hub-Signature-256": sign_meta(body, APP_SECRET), "Content-Type": "application/json"}


# ---------------------------------------------------------------- GET (verificação)


def test_verificacao_ok(meta_env, client):
    r = client.get(
        URL, params={"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "1158"}
    )
    assert r.status_code == 200 and r.text == "1158"
    assert r.headers["content-type"].startswith("text/plain")


@pytest.mark.parametrize(
    "params",
    [
        {"hub.mode": "subscribe", "hub.verify_token": "errado", "hub.challenge": "1"},
        {"hub.mode": "unsubscribe", "hub.verify_token": VERIFY, "hub.challenge": "1"},
        {"hub.mode": "subscribe", "hub.challenge": "1"},
        {"hub.mode": "subscribe", "hub.verify_token": VERIFY},
        {},
    ],
)
def test_verificacao_recusada(meta_env, client, params):
    assert client.get(URL, params=params).status_code == 403


def test_verificacao_com_token_vazio_no_servidor(monkeypatch, client):
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "")
    r = client.get(
        URL, params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"}
    )
    assert r.status_code == 403


# ---------------------------------------------------------------- POST (autenticação)


def test_meta_assinatura_invalida_401(meta_env, client):
    body = body_of("messages_text_familia")
    r = client.post(URL, content=body, headers={"X-Hub-Signature-256": "sha256=" + "0" * 64})
    assert r.status_code == 401


def test_meta_sem_assinatura_401(meta_env, client):
    assert client.post(URL, content=body_of("messages_text_familia")).status_code == 401


def test_meta_app_secret_vazio_401(monkeypatch, client):
    monkeypatch.setenv("BSP_PROVIDER", "meta_direct")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "")
    body = body_of("messages_text_familia")
    r = client.post(URL, content=body, headers={"X-Hub-Signature-256": sign_meta(body, "")})
    assert r.status_code == 401


def test_360_segredo_errado_401(d360_env, client):
    body = body_of("messages_text_familia")
    assert client.post(URL, content=body, headers={"X-Webhook-Secret": "x"}).status_code == 401
    assert client.post(URL + "?token=x", content=body).status_code == 401


def test_360_segredo_curto_401(monkeypatch, client):
    monkeypatch.setenv("BSP_PROVIDER", "360dialog")
    monkeypatch.setenv("WHATSAPP_WEBHOOK_SECRET", "curto")
    body = body_of("messages_text_familia")
    assert client.post(URL, content=body, headers={"X-Webhook-Secret": "curto"}).status_code == 401


def test_provedor_outro_503(monkeypatch, client):
    monkeypatch.setenv("BSP_PROVIDER", "outro")
    assert client.post(URL, content=b"{}").status_code == 503


def test_corpo_invalido_400(meta_env, client):
    for body in (b"nao-e-json", b"[1,2]"):
        assert client.post(URL, content=body, headers=meta_headers(body)).status_code == 400


# ---------------------------------------------------------------- POST (gravação)


def _count(session_factory) -> int:
    with session_factory() as s:
        return s.scalar(select(func.count()).select_from(RawEvent))


@pytest.mark.db
def test_meta_grava_cifrado_e_responde_rapido(meta_env, db_client, session_factory):
    body = body_of("messages_text_familia")
    start = time.perf_counter()
    r = db_client.post(URL, content=body, headers=meta_headers(body))
    elapsed = time.perf_counter() - start
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert elapsed < 2.0
    with session_factory() as s:
        ev = s.scalar(select(RawEvent))
        assert ev.provider == "meta_direct" and ev.processed is False
        assert json.loads(ev.payload) == json.loads(body)
        raw = s.connection().exec_driver_sql("SELECT payload FROM raw_events").scalar()
        assert "pensão" not in raw and decrypt_text(raw) == body.decode()


@pytest.mark.db
def test_reenvio_identico_nao_duplica(meta_env, db_client, session_factory):
    body = body_of("messages_audio_familia")
    for _ in range(3):
        assert db_client.post(URL, content=body, headers=meta_headers(body)).status_code == 200
    assert _count(session_factory) == 1


@pytest.mark.db
def test_360_aceita_cabecalho_e_query(d360_env, db_client, session_factory):
    a, b = body_of("messages_text_familia"), body_of("messages_audio_familia")
    assert (
        db_client.post(URL, content=a, headers={"X-Webhook-Secret": HOOK_SECRET}).status_code == 200
    )
    assert db_client.post(f"{URL}?token={HOOK_SECRET}", content=b).status_code == 200
    assert _count(session_factory) == 2
    with session_factory() as s:
        assert {e.provider for e in s.scalars(select(RawEvent))} == {"360dialog"}


@pytest.mark.db
def test_todos_os_cenarios_do_simulador_sao_aceitos(meta_env, db_client, session_factory):
    names = list(scenarios())
    for name in names:
        body = body_of(name)
        assert db_client.post(URL, content=body, headers=meta_headers(body)).status_code == 200
    assert _count(session_factory) == len(names)


@pytest.mark.db
def test_logs_sem_conteudo_nem_segredo(d360_env, db_client, caplog):
    from app.core.logging import PIIMaskingFilter

    caplog.handler.addFilter(PIIMaskingFilter())
    caplog.set_level(logging.DEBUG)
    body = body_of("messages_text_familia")
    db_client.post(f"{URL}?token={HOOK_SECRET}", content=body)
    db_client.post(URL, content=body, headers={"X-Webhook-Secret": "errado"})
    joined = "\n".join(
        caplog.handler.format(r) + json.dumps(vars(r), default=str) for r in caplog.records
    )
    for sensivel in (HOOK_SECRET, "pensão", "5551911110000", "Fulana"):
        assert sensivel not in joined


# ---------------------------------------------------------------- garantia: só leitura


# Escritas permitidas: o webhook (só recebe) e as ações do painel e do atalho.
# Nenhuma delas fala com o WhatsApp; uma rota POST nova precisa entrar aqui.
ALLOWED_POST = {
    URL,
    "/painel/importar",
    "/painel/compartilhar",
    "/painel/importar/{import_id}/telefone",
    "/painel/importar/{import_id}/confirmar",
    "/painel/importar/{import_id}/cancelar",
    "/painel/importar/{import_id}/desfazer",
    "/painel/aparelhos",
    "/painel/aparelhos/{token_id}/revogar",
    "/api/importacoes/atalho",
}


def test_nenhuma_rota_de_envio(app):
    routes = all_routes(app)
    assert len(routes) > 10  # a varredura enxerga as rotas dos routers incluídos
    posts = set()
    for path, methods in routes:
        assert "send" not in path.lower() and "mensage" not in path.lower()
        if methods & {"POST", "PUT", "PATCH", "DELETE"}:
            posts.add(path)
    contacts = {p for p in posts if p.startswith("/painel/contatos")}
    assert posts - contacts == ALLOWED_POST
