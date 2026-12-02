"""Autenticação PROVISÓRIA do painel: HTTP Basic, só sobre HTTPS.

⚠ A etapa 11 troca o corpo de `require_panel_user` por login + 2FA e remove o
Basic. Não pode ir para produção assim (docs/decisoes.md D28, prompts/13).

Bloqueio após 5 erros seguidos:
- IP público conhecido (informado pelo Caddy): 15 min, só para aquele IP;
- IP não determinado (privado, gateway, inválido): espera crescente por usuário,
  com teto de 60 s, para que um invasor não tranque a advogada do lado de fora.
Os contadores ficam em memória: a API roda em um processo só.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import ipaddress
import logging
import threading
import time
from dataclasses import dataclass

from fastapi import HTTPException, Request

from app.core.config import get_settings

logger = logging.getLogger(__name__)

MIN_PASSWORD_LENGTH = 16
MAX_FAILURES = 5
IP_BLOCK_SECONDS = 15 * 60
USER_WAIT_CAP_SECONDS = 60
FORGET_SECONDS = 60 * 60
MAX_BUCKETS = 10_000

NO_STORE = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
}


def _now() -> float:
    return time.monotonic()


@dataclass
class _Bucket:
    failures: int = 0
    blocked_until: float = 0.0
    last_seen: float = 0.0


class AttemptLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def wait_seconds(self, key: str) -> int:
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                return 0
            return max(0, int(bucket.blocked_until - _now() + 0.999))

    def failure(self, key: str, by_ip: bool) -> None:
        now = _now()
        with self._lock:
            self._prune(now)
            bucket = self._buckets.setdefault(key, _Bucket())
            bucket.failures += 1
            bucket.last_seen = now
            if bucket.failures < MAX_FAILURES:
                return
            if by_ip:
                bucket.blocked_until = now + IP_BLOCK_SECONDS
                bucket.failures = 0
            else:
                wait = 2 ** min(bucket.failures - MAX_FAILURES + 1, 10)
                bucket.blocked_until = now + min(wait, USER_WAIT_CAP_SECONDS)

    def success(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    def _prune(self, now: float) -> None:
        for key in [
            k
            for k, b in self._buckets.items()
            if b.last_seen < now - FORGET_SECONDS and b.blocked_until < now
        ]:
            del self._buckets[key]
        while len(self._buckets) >= MAX_BUCKETS:
            # Descarta primeiro quem não está bloqueado e está há mais tempo parado.
            oldest = min(
                self._buckets,
                key=lambda k: (self._buckets[k].blocked_until > now, self._buckets[k].last_seen),
            )
            del self._buckets[oldest]


limiter = AttemptLimiter()


def client_ip_key(request: Request) -> str | None:
    """IP público do cliente, já resolvido pelo uvicorn a partir do Caddy. None se incerto."""
    try:
        ip = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if not ip.is_global:
        return None  # Caddy, gateway do Docker, rede interna: não identifica o cliente
    if isinstance(ip, ipaddress.IPv6Address):
        return f"ip:{ipaddress.ip_network((ip, 64), strict=False)}"
    return f"ip:{ip}"


def _credentials(request: Request) -> tuple[str, str] | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "basic" or not value:
        return None
    try:
        user, sep, password = base64.b64decode(value, validate=True).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return ("", "")
    return (user, password) if sep else ("", "")


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _unauthorized() -> HTTPException:
    return HTTPException(
        401,
        "Acesso restrito.",
        headers={**NO_STORE, "WWW-Authenticate": 'Basic realm="Painel", charset="UTF-8"'},
    )


def require_panel_user(request: Request) -> str:
    """Única porta de entrada do painel. A etapa 11 substitui só esta função."""
    settings = get_settings()
    expected_user = settings.PANEL_USER
    expected_password = settings.PANEL_PASSWORD.get_secret_value()
    if not expected_user or len(expected_password) < MIN_PASSWORD_LENGTH:
        logger.error("painel: credencial não configurada; acesso recusado")
        raise HTTPException(503, "Painel não configurado.", headers=NO_STORE)
    if request.url.scheme != "https":
        raise HTTPException(403, "Use HTTPS.", headers=NO_STORE)

    given = _credentials(request)
    user, password = given or ("", "")
    user_ok = _same(user, expected_user)
    ip_key = client_ip_key(request)
    key = ip_key or ("user:panel" if user_ok else "user:other")

    if given is None and ip_key is None:
        raise _unauthorized()
    wait = limiter.wait_seconds(key)
    if wait:
        raise HTTPException(
            429,
            "Muitas tentativas. Aguarde e tente de novo.",
            headers={**NO_STORE, "Retry-After": str(wait)},
        )
    if given is None:
        raise _unauthorized()
    password_ok = _same(password, expected_password)
    if not (user_ok & password_ok):
        limiter.failure(key, by_ip=ip_key is not None)
        logger.warning("painel: credencial recusada", extra={"by_ip": ip_key is not None})
        raise _unauthorized()
    limiter.success(key)
    return expected_user


def require_same_origin(request: Request) -> None:
    """O navegador reenvia o Basic sozinho: toda escrita precisa vir da própria página."""
    if request.method in ("GET", "HEAD"):
        return
    expected = f"https://{request.headers.get('host', '')}"
    if (
        request.headers.get("origin") != expected
        or request.headers.get("x-requested-with") != "painel"
    ):
        raise HTTPException(403, "Origem inválida.", headers=NO_STORE)
