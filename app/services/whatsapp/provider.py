"""Adaptador de provedor da WhatsApp Cloud API (somente leitura).

Interface única para:
- `meta_direct`: app próprio de Tech Provider. Webhooks assinados pela Meta com
  `X-Hub-Signature-256` (HMAC-SHA256 do corpo bruto com o app secret).
- `360dialog`: BSP oficial. O webhook é autenticado por um segredo longo e
  aleatório (`WHATSAPP_WEBHOOK_SECRET`) enviado no cabeçalho `X-Webhook-Secret`
  ou no parâmetro `?token=` da URL cadastrada. **Modo a confirmar na
  documentação atual da 360dialog** (docs/decisoes.md, D13).
- `outro`: TODO. Cada BSP novo precisa de um adaptador com verificação e
  download de mídia próprios. Até lá, o webhook responde 503 (falha fechada).

Este módulo NÃO envia mensagens. Só verifica webhooks e baixa mídia.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.core.config import Settings, get_settings

MIN_WEBHOOK_SECRET_LENGTH = 32
SIGNATURE_HEADER = "x-hub-signature-256"
D360_SECRET_HEADER = "x-webhook-secret"  # noqa: S105 - nome do cabeçalho
D360_SECRET_QUERY = "token"  # noqa: S105 - nome do parâmetro
HTTP_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class ProviderNotConfiguredError(RuntimeError):
    """Provedor sem adaptador ou configuração obrigatória ausente."""


class MediaDownloadError(RuntimeError):
    """Falha ao obter mídia do provedor. Não carrega conteúdo nem URL."""


@dataclass(frozen=True)
class MediaInfo:
    media_id: str
    url: str
    mime_type: str | None
    sha256: str | None
    file_size: int | None


class WhatsAppProvider(Protocol):
    name: str

    def verify_webhook(
        self, headers: Mapping[str, str], query: Mapping[str, str], body: bytes
    ) -> bool: ...

    def media_info(self, media_id: str) -> MediaInfo: ...

    def download_media(self, media_id: str) -> tuple[bytes, str | None]: ...


def _lower(headers: Mapping[str, str]) -> dict[str, str]:
    return {k.lower(): v for k, v in headers.items()}


def verify_meta_signature(secret: str, body: bytes, header_value: str | None) -> bool:
    """Valida `sha256=<hex>` em tempo constante. Segredo vazio → sempre falso."""
    if not secret or not header_value or not header_value.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header_value.removeprefix("sha256=").strip().lower())


def _parse_media_info(media_id: str, data: dict) -> MediaInfo:
    url = data.get("url")
    if not isinstance(url, str) or not url:
        raise MediaDownloadError("resposta de mídia sem url")
    size = data.get("file_size")
    return MediaInfo(
        media_id=media_id,
        url=url,
        mime_type=data.get("mime_type"),
        sha256=data.get("sha256"),
        file_size=int(size) if size is not None else None,
    )


class _BaseProvider:
    name = "base"

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self._client = client

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=True)
        return self._client

    def _auth_headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _media_info_url(self, media_id: str) -> str:
        raise NotImplementedError

    def _download_url(self, info: MediaInfo) -> str:
        return info.url

    def media_info(self, media_id: str) -> MediaInfo:
        try:
            resp = self._http().get(self._media_info_url(media_id), headers=self._auth_headers())
            resp.raise_for_status()
            return _parse_media_info(media_id, resp.json())
        except (httpx.HTTPError, ValueError) as exc:
            raise MediaDownloadError(f"falha ao consultar mídia ({type(exc).__name__})") from None

    def download_media(self, media_id: str) -> tuple[bytes, str | None]:
        """Baixa a mídia. A URL vale ~5 min: consulta e download vão juntos."""
        info = self.media_info(media_id)
        try:
            resp = self._http().get(self._download_url(info), headers=self._auth_headers())
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise MediaDownloadError(f"falha ao baixar mídia ({type(exc).__name__})") from None
        data = resp.content
        if info.sha256 and hashlib.sha256(data).hexdigest() != info.sha256.lower():
            raise MediaDownloadError("sha256 da mídia não confere")
        return data, info.mime_type or resp.headers.get("content-type")


class MetaDirectProvider(_BaseProvider):
    name = "meta_direct"

    def verify_webhook(
        self, headers: Mapping[str, str], query: Mapping[str, str], body: bytes
    ) -> bool:
        secret = self.settings.WHATSAPP_APP_SECRET.get_secret_value()
        return verify_meta_signature(secret, body, _lower(headers).get(SIGNATURE_HEADER))

    def _auth_headers(self) -> dict[str, str]:
        token = self.settings.WHATSAPP_ACCESS_TOKEN.get_secret_value()
        if not token:
            raise ProviderNotConfiguredError("WHATSAPP_ACCESS_TOKEN ausente")
        return {"Authorization": f"Bearer {token}"}

    def _media_info_url(self, media_id: str) -> str:
        base = self.settings.WHATSAPP_GRAPH_BASE_URL.rstrip("/")
        return f"{base}/{self.settings.WHATSAPP_GRAPH_VERSION}/{media_id}"


class Dialog360Provider(_BaseProvider):
    name = "360dialog"

    def verify_webhook(
        self, headers: Mapping[str, str], query: Mapping[str, str], body: bytes
    ) -> bool:
        expected = self.settings.WHATSAPP_WEBHOOK_SECRET.get_secret_value()
        if len(expected) < MIN_WEBHOOK_SECRET_LENGTH:
            return False  # segredo ausente ou fraco: falha fechada
        lowered = _lower(headers)
        given = lowered.get(D360_SECRET_HEADER) or query.get(D360_SECRET_QUERY) or ""
        if not hmac.compare_digest(expected.encode("utf-8"), given.encode("utf-8")):
            return False
        # Se a requisição vier também assinada pela Meta e houver app secret, valida.
        signature = lowered.get(SIGNATURE_HEADER)
        app_secret = self.settings.WHATSAPP_APP_SECRET.get_secret_value()
        if signature and app_secret:
            return verify_meta_signature(app_secret, body, signature)
        return True

    def _auth_headers(self) -> dict[str, str]:
        key = self.settings.D360_API_KEY.get_secret_value()
        if not key:
            raise ProviderNotConfiguredError("D360_API_KEY ausente")
        return {"D360-API-KEY": key}

    def _media_info_url(self, media_id: str) -> str:
        return f"{self.settings.D360_BASE_URL.rstrip('/')}/{media_id}"

    def _download_url(self, info: MediaInfo) -> str:
        """Troca o host `lookaside.fbsbx.com` pelo da 360dialog (mantém path e query)."""
        src = urlsplit(info.url)
        base = urlsplit(self.settings.D360_BASE_URL)
        return urlunsplit((base.scheme, base.netloc, src.path, src.query, ""))


def get_provider(
    settings: Settings | None = None, client: httpx.Client | None = None
) -> WhatsAppProvider:
    settings = settings or get_settings()
    match settings.BSP_PROVIDER:
        case "meta_direct":
            return MetaDirectProvider(settings, client)
        case "360dialog":
            return Dialog360Provider(settings, client)
        case _:
            # TODO(etapa futura): adaptador para outros BSPs oficiais.
            raise ProviderNotConfiguredError(f"provedor sem adaptador: {settings.BSP_PROVIDER}")
