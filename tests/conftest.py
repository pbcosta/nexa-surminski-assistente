"""Configuração comum dos testes. Somente dados FICTÍCIOS."""

import os

import pytest
from cryptography.fernet import Fernet

# Chave efêmera, gerada a cada execução: nenhum segredo real é usado nos testes.
os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode()

from app.core import crypto
from app.core.config import get_settings


@pytest.fixture
def media_dir(tmp_path, monkeypatch):
    """MEDIA_DIR descartável por teste."""
    path = tmp_path / "midia"
    path.mkdir()
    monkeypatch.setenv("MEDIA_DIR", str(path))
    get_settings.cache_clear()
    return path


@pytest.fixture(autouse=True)
def _clear_caches():
    get_settings.cache_clear()
    crypto._fernet_for.cache_clear()
    crypto._hmac_key_for.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def whatsapp_enabled(monkeypatch):
    """App com a WhatsApp Cloud API LIGADA (testes das etapas 02 e 03; desligada em
    produção nesta fase, D40). Devolve uma instância própria da aplicação."""
    monkeypatch.setenv("WHATSAPP_CLOUD_ENABLED", "true")
    get_settings.cache_clear()
    from app.main import create_app

    app = create_app()
    get_settings.cache_clear()  # o teste ainda pode mudar outras variáveis
    return app


# ---------------------------------------------------------------- banco descartável
# Base própria (`<banco>_test_wh`), separada da usada em test_db.py, para os testes
# de webhooks. Pulada se o Postgres estiver fora do ar (docker compose up -d db).

DATA_TABLES = (
    "daily_logs",
    "case_sheets",
    "field_evidences",
    "clients",
    "audit_logs",
    "chat_aliases",
    "chat_imports",
    "upload_tokens",
    "usage_logs",
    "history_sync_chunks",
    "system_alerts",
    "media",
    "messages",
    "contacts",
    "raw_events",
)


@pytest.fixture(scope="session")
def pg_engine():
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import OperationalError

    base = make_url(get_settings().DATABASE_URL)
    test_url = base.set(database=f"{base.database}_test_wh")
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{test_url.database}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{test_url.database}"'))
    except OperationalError:
        admin.dispose()
        pytest.skip("PostgreSQL indisponível (docker compose up -d db)")
    url = test_url.render_as_string(hide_password=False)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    yield engine
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{test_url.database}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture
def session_factory(pg_engine):
    """Fábrica de sessões sobre a base de teste, com as tabelas limpas a cada teste."""
    from sqlalchemy import text
    from sqlalchemy.orm import sessionmaker

    with pg_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(DATA_TABLES)} RESTART IDENTITY CASCADE"))
    return sessionmaker(bind=pg_engine, expire_on_commit=False)


@pytest.fixture
def web(session_factory, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api import panel_auth
    from app.core.db import get_session
    from app.main import app

    monkeypatch.setenv("PANEL_USER", "dra")
    monkeypatch.setenv("PANEL_PASSWORD", "senha-ficticia-longa")
    get_settings.cache_clear()  # importar app.main já leu as configurações
    panel_auth.limiter.reset()

    def _session():
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    with TestClient(
        app,
        base_url="https://painel.test",
        headers={"Origin": "https://painel.test", "X-Requested-With": "painel"},
    ) as c:
        c.auth = ("dra", "senha-ficticia-longa")
        yield c
    app.dependency_overrides.clear()
