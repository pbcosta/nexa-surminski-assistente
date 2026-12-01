from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.core.db import get_session
from app.main import app


class _OkSession:
    def execute(self, *_a, **_k):
        return None


class _BrokenSession:
    def execute(self, *_a, **_k):
        raise OperationalError("SELECT 1", {}, Exception("conexão recusada"))


def _client_with(session) -> TestClient:
    app.dependency_overrides[get_session] = lambda: session
    return TestClient(app)


def teardown_function():
    app.dependency_overrides.clear()


def test_health_ok():
    r = _client_with(_OkSession()).get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "database": "ok"}


def test_health_banco_fora_retorna_503():
    r = _client_with(_BrokenSession()).get("/health")
    assert r.status_code == 503
    assert r.json()["database"] == "error"


def test_nao_ha_rota_de_envio_nem_docs_publicas():
    paths = {getattr(r, "path", "") for r in app.routes}
    assert not any("send" in p or "messages" in p for p in paths)
    client = TestClient(app)
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
