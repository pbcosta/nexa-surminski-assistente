"""Adaptador de provedor: verificação do webhook e download de mídia (sem rede)."""

import hashlib

import httpx
import pytest

from app.core.config import Settings
from app.services.whatsapp.provider import (
    Dialog360Provider,
    MediaDownloadError,
    MetaDirectProvider,
    ProviderNotConfiguredError,
    get_provider,
    verify_meta_signature,
)
from scripts.simulate_webhook import sign_meta

APP_SECRET = "segredo-de-app-ficticio"
HOOK_SECRET = "s" * 48
BODY = b'{"object":"whatsapp_business_account","entry":[]}'


def settings(**kw) -> Settings:
    base = {"ENCRYPTION_KEY": "x"}
    return Settings(_env_file=None, **{**base, **kw})


# ---------------------------------------------------------------- meta_direct


def test_meta_assinatura_valida():
    p = MetaDirectProvider(settings(WHATSAPP_APP_SECRET=APP_SECRET))
    headers = {"X-Hub-Signature-256": sign_meta(BODY, APP_SECRET)}
    assert p.verify_webhook(headers, {}, BODY)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Hub-Signature-256": "sha256=" + "0" * 64},
        {"X-Hub-Signature-256": sign_meta(BODY, "outro-segredo")},
        {"X-Hub-Signature-256": "md5=abc"},
    ],
)
def test_meta_assinatura_invalida(headers):
    p = MetaDirectProvider(settings(WHATSAPP_APP_SECRET=APP_SECRET))
    assert not p.verify_webhook(headers, {}, BODY)


def test_meta_corpo_alterado_invalida():
    p = MetaDirectProvider(settings(WHATSAPP_APP_SECRET=APP_SECRET))
    headers = {"X-Hub-Signature-256": sign_meta(BODY, APP_SECRET)}
    assert not p.verify_webhook(headers, {}, BODY + b" ")


def test_meta_segredo_vazio_recusa_tudo():
    assert not verify_meta_signature("", BODY, sign_meta(BODY, ""))
    p = MetaDirectProvider(settings())
    assert not p.verify_webhook({"X-Hub-Signature-256": sign_meta(BODY, "")}, {}, BODY)


# ---------------------------------------------------------------- 360dialog


def test_360_segredo_no_cabecalho_ou_na_query():
    p = Dialog360Provider(settings(WHATSAPP_WEBHOOK_SECRET=HOOK_SECRET))
    assert p.verify_webhook({"X-Webhook-Secret": HOOK_SECRET}, {}, BODY)
    assert p.verify_webhook({}, {"token": HOOK_SECRET}, BODY)


@pytest.mark.parametrize(
    ("headers", "query"),
    [({}, {}), ({"X-Webhook-Secret": "errado"}, {}), ({}, {"token": HOOK_SECRET[:-1]})],
)
def test_360_segredo_errado(headers, query):
    p = Dialog360Provider(settings(WHATSAPP_WEBHOOK_SECRET=HOOK_SECRET))
    assert not p.verify_webhook(headers, query, BODY)


def test_360_segredo_curto_ou_vazio_recusa_tudo():
    curto = "c" * 31
    p = Dialog360Provider(settings(WHATSAPP_WEBHOOK_SECRET=curto))
    assert not p.verify_webhook({"X-Webhook-Secret": curto}, {}, BODY)
    p = Dialog360Provider(settings())
    assert not p.verify_webhook({"X-Webhook-Secret": ""}, {}, BODY)


def test_360_com_assinatura_meta_tambem_valida():
    p = Dialog360Provider(
        settings(WHATSAPP_WEBHOOK_SECRET=HOOK_SECRET, WHATSAPP_APP_SECRET=APP_SECRET)
    )
    ok = {"X-Webhook-Secret": HOOK_SECRET, "X-Hub-Signature-256": sign_meta(BODY, APP_SECRET)}
    bad = {"X-Webhook-Secret": HOOK_SECRET, "X-Hub-Signature-256": "sha256=" + "0" * 64}
    assert p.verify_webhook(ok, {}, BODY)
    assert not p.verify_webhook(bad, {}, BODY)


def test_fabrica_por_bsp_provider():
    assert get_provider(settings(BSP_PROVIDER="meta_direct")).name == "meta_direct"
    assert get_provider(settings(BSP_PROVIDER="360dialog")).name == "360dialog"
    with pytest.raises(ProviderNotConfiguredError):
        get_provider(settings(BSP_PROVIDER="outro"))


# ---------------------------------------------------------------- mídia

MEDIA = b"bytes de audio ficticio"


def _transport(seen: list[httpx.Request], info_host: str, file_url: str, sha=None):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == info_host and "attachments" not in request.url.path:
            return httpx.Response(
                200,
                json={
                    "url": file_url,
                    "mime_type": "audio/ogg",
                    "sha256": sha or hashlib.sha256(MEDIA).hexdigest(),
                    "file_size": len(MEDIA),
                    "id": "MID",
                    "messaging_product": "whatsapp",
                },
            )
        return httpx.Response(200, content=MEDIA, headers={"content-type": "audio/ogg"})

    return httpx.MockTransport(handler)


def test_meta_download_usa_bearer_e_versao():
    seen: list[httpx.Request] = []
    file_url = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1"
    client = httpx.Client(transport=_transport(seen, "graph.facebook.com", file_url))
    p = MetaDirectProvider(
        settings(WHATSAPP_ACCESS_TOKEN="tok-ficticio", WHATSAPP_GRAPH_VERSION="v99.0"), client
    )
    data, mime = p.download_media("MID")
    assert data == MEDIA and mime == "audio/ogg"
    assert str(seen[0].url) == "https://graph.facebook.com/v99.0/MID"
    assert str(seen[1].url) == file_url
    assert all(r.headers["Authorization"] == "Bearer tok-ficticio" for r in seen)


def test_360_download_reescreve_host():
    seen: list[httpx.Request] = []
    file_url = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1&ext=2&hash=3"
    client = httpx.Client(transport=_transport(seen, "waba-v2.360dialog.io", file_url))
    p = Dialog360Provider(settings(D360_API_KEY="chave-ficticia"), client)
    data, _ = p.download_media("MID")
    assert data == MEDIA
    assert str(seen[0].url) == "https://waba-v2.360dialog.io/MID"
    assert str(seen[1].url) == (
        "https://waba-v2.360dialog.io/whatsapp_business/attachments/?mid=1&ext=2&hash=3"
    )
    assert all(r.headers["D360-API-KEY"] == "chave-ficticia" for r in seen)
    assert all("Authorization" not in r.headers for r in seen)


def test_download_sha_divergente_falha():
    seen: list[httpx.Request] = []
    client = httpx.Client(
        transport=_transport(seen, "graph.facebook.com", "https://x.test/f", sha="00")
    )
    p = MetaDirectProvider(settings(WHATSAPP_ACCESS_TOKEN="t"), client)
    with pytest.raises(MediaDownloadError, match="sha256"):
        p.download_media("MID")


def test_download_erro_http_nao_vaza_url():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    p = MetaDirectProvider(settings(WHATSAPP_ACCESS_TOKEN="t"), client)
    with pytest.raises(MediaDownloadError) as exc:
        p.download_media("MID")
    assert "graph.facebook.com" not in str(exc.value)


def test_download_sem_credencial():
    with pytest.raises(ProviderNotConfiguredError):
        MetaDirectProvider(settings()).media_info("MID")
    with pytest.raises(ProviderNotConfiguredError):
        Dialog360Provider(settings()).media_info("MID")
