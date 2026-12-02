"""Autenticação provisória do painel: config, HTTPS, bloqueio e os dois cenários de IP."""

import base64

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.api import panel_auth
from app.api.imports import router
from app.core.db import get_session
from app.main import app

USER = "dra-ficticia"
PASSWORD = "senha-ficticia-longa"
CADDY = "172.30.42.10"
URL = "/painel/arquivos/painel.css"  # rota do painel que não usa banco
IP_A, IP_B = "8.8.8.8", "1.1.1.1"


@pytest.fixture(autouse=True)
def panel_env(monkeypatch):
    monkeypatch.setenv("PANEL_USER", USER)
    monkeypatch.setenv("PANEL_PASSWORD", PASSWORD)
    panel_auth.limiter.reset()
    yield
    panel_auth.limiter.reset()
    app.dependency_overrides.clear()


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1000.0

    monkeypatch.setattr(panel_auth, "_now", lambda: Clock.now)
    return Clock


def basic(user=USER, password=PASSWORD) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def via_proxy(peer: str = CADDY) -> TestClient:
    """App atrás do middleware REAL do uvicorn, confiando só no IP do Caddy."""
    proxied = ProxyHeadersMiddleware(app, trusted_hosts=CADDY)
    return TestClient(proxied, base_url="http://painel.test", client=(peer, 5000))


def get(client, ip=None, headers=None, scheme="https"):
    h = dict(headers or {})
    if scheme:
        h["X-Forwarded-Proto"] = scheme
    if ip:
        h["X-Forwarded-For"] = ip
    return client.get(URL, headers=h)


def test_sem_usuario_ou_senha_curta_recusa_tudo(monkeypatch):
    c = via_proxy()
    for user, password in (("", PASSWORD), (USER, ""), (USER, "x" * 15)):
        monkeypatch.setenv("PANEL_USER", user)
        monkeypatch.setenv("PANEL_PASSWORD", password)
        panel_auth.get_settings.cache_clear()
        assert get(c, IP_A, basic(user, password)).status_code == 503


def test_so_https():
    r = get(via_proxy(), IP_A, basic(), scheme="http")
    assert r.status_code == 403
    assert "www-authenticate" not in r.headers


def test_x_forwarded_proto_de_origem_nao_confiavel_e_ignorado():
    assert get(via_proxy(peer="9.9.9.9"), IP_A, basic()).status_code == 403


def test_acesso_e_cabecalhos():
    c = via_proxy()
    r = get(c, IP_A)
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Basic")
    r = get(c, IP_A, basic())
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in r.headers["content-security-policy"]


@pytest.mark.parametrize(
    "headers",
    [
        basic(password="errada-errada-errada"),
        basic(user="outra"),
        {"Authorization": "Basic %%%"},
        {"Authorization": "Basic " + base64.b64encode(b"sem-separador").decode()},
        {"Authorization": "Bearer abc"},
        basic(password="sênha-ç"),
    ],
)
def test_credencial_invalida(headers):
    assert get(via_proxy(), IP_A, headers).status_code == 401


def test_usa_comparacao_em_tempo_constante(monkeypatch):
    calls = []
    real = panel_auth.hmac.compare_digest
    monkeypatch.setattr(
        panel_auth.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b)
    )
    get(via_proxy(), IP_A, basic(user="outra", password="errada"))
    assert len(calls) == 2  # compara os dois, mesmo com usuário errado


# ------------------------------------------------ cenário (a): IP real pelo Caddy


def test_bloqueio_vale_so_para_o_ip_do_invasor(clock):
    c = via_proxy()
    for _ in range(5):
        assert get(c, IP_A, basic(password="errada")).status_code == 401
    r = get(c, IP_A, basic())  # mesmo com a senha certa
    assert r.status_code == 429 and r.headers["retry-after"] == "900"
    assert get(c, IP_B, basic()).status_code == 200  # a advogada continua entrando
    clock.now += 899
    assert get(c, IP_A, basic()).status_code == 429
    clock.now += 2
    assert get(c, IP_A, basic()).status_code == 200


def test_acerto_zera_e_falta_de_credencial_nao_conta(clock):
    c = via_proxy()
    for _ in range(3):
        for _ in range(4):
            get(c, IP_A, basic(password="errada"))
        for _ in range(10):
            get(c, IP_A)
        assert get(c, IP_A, basic()).status_code == 200


def test_ip_forjado_no_inicio_da_lista_nao_escapa_do_bloqueio(clock):
    c = via_proxy()
    for i in range(5):
        get(c, f"4.4.4.{i}, {IP_A}", basic(password="errada"))
    assert get(c, f"4.4.4.9, {IP_A}", basic()).status_code == 429


def test_x_forwarded_for_de_origem_nao_confiavel_e_ignorado():
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["client"][0])

    import asyncio

    scope = {
        "type": "http",
        "scheme": "http",
        "client": ("9.9.9.9", 1),
        "headers": [(b"x-forwarded-for", IP_A.encode())],
    }
    asyncio.run(ProxyHeadersMiddleware(inner, trusted_hosts=CADDY)(scope, None, None))
    assert seen == ["9.9.9.9"]


def test_ipv6_agrupado_por_64(clock):
    c = via_proxy()
    for i in range(5):
        get(c, f"2606:4700:1:1::{i + 1}", basic(password="errada"))
    assert get(c, "2606:4700:1:1::ffff", basic()).status_code == 429
    assert get(c, "2606:4700:1:2::1", basic()).status_code == 200


# ------------------------------------------------ cenário (b): IP não determinado


@pytest.mark.parametrize("ip", [None, "172.30.42.1", "10.0.0.5", "lixo"])
def test_ip_indeterminado_espera_crescente_com_teto(clock, ip):
    c = via_proxy()
    for _ in range(5):
        assert get(c, ip, basic(password="errada")).status_code == 401
    waits = []
    for _ in range(8):
        r = get(c, ip, basic())
        assert r.status_code == 429
        waits.append(int(r.headers["retry-after"]))
        clock.now += waits[-1]
        assert get(c, ip, basic(password="errada")).status_code == 401
    assert waits == [2, 4, 8, 16, 32, 60, 60, 60]  # nunca 15 min
    clock.now += 60
    assert get(c, ip, basic()).status_code == 200  # a advogada entra após a espera
    assert get(c, ip, basic(password="errada")).status_code == 401  # contagem zerada
    assert get(c, ip, basic()).status_code == 200


def test_ip_indeterminado_outro_usuario_nao_tranca_a_advogada(clock):
    c = via_proxy()
    for i in range(20):
        get(c, None, basic(user=f"invasor{i}", password="x"))
    assert get(c, None, basic()).status_code == 200


def test_memoria_limitada(clock, monkeypatch):
    monkeypatch.setattr(panel_auth, "MAX_BUCKETS", 10)
    lim = panel_auth.AttemptLimiter()
    for _ in range(5):
        lim.failure("ip:bloqueado", by_ip=True)
    for i in range(50):
        lim.failure(f"ip:{i}", by_ip=True)
    assert len(lim._buckets) <= 10
    assert lim.wait_seconds("ip:bloqueado") > 0  # bloqueados saem por último


# ------------------------------------------------ rotas e CSRF


def test_todas_as_rotas_do_painel_exigem_login():
    app.dependency_overrides[get_session] = lambda: None
    c = via_proxy()
    n = 0
    for route in router.routes:
        path = route.path.replace("{import_id}", "1").replace("{name}", "painel.css")
        for method in route.methods:
            r = c.request(
                method, path, headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": IP_A}
            )
            assert r.status_code == 401, (method, path)
            n += 1
    assert n >= 7


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"Origin": "https://painel.test"},
        {"X-Requested-With": "painel"},
        {"Origin": "https://mal.test", "X-Requested-With": "painel"},
    ],
)
def test_csrf(extra):
    app.dependency_overrides[get_session] = lambda: None
    r = via_proxy().post(
        "/painel/importar",
        headers={
            **basic(),
            **extra,
            "X-Forwarded-Proto": "https",
            "X-Forwarded-For": IP_A,
        },
        content=b"x",
    )
    assert r.status_code == 403


def test_compose_confia_so_no_caddy():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    compose = (root / "docker-compose.yml").read_text()
    assert f'"--forwarded-allow-ips", "{CADDY}"' in compose
    assert f"ipv4_address: {CADDY}" in compose
    assert '"--forwarded-allow-ips", "*"' not in (root / "Dockerfile").read_text()
