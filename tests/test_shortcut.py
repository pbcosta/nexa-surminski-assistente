"""Atalho do iPhone: token de envio, rota, multipart em streaming. Dados FICTÍCIOS."""

import logging
import random
import tempfile
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.api.panel_auth import limiter as panel_limiter
from app.core.config import get_settings
from app.core.db import get_session
from app.domain.models import ChatImport, ChatImportStatus, Contact, Message, UploadToken
from app.main import app
from app.services import upload_tokens
from app.services.chat_import.errors import ImportRefusedError
from app.services.chat_import.multipart import FileExtractor, boundary_of
from tests.export_helpers import (
    ANA,
    DRA,
    FONE,
    WA,
    add_contact,
    android_named_zip,
    android_zip,
    lines,
)

URL = "/api/importacoes/atalho"
B = "----LimiteFicticio7MA4YWxkTrZu0gW"


@pytest.fixture
def api(session_factory, media_dir):
    """Cliente SEM login do painel (o atalho só tem o token)."""

    def _session():
        with session_factory() as s:
            yield s

    upload_tokens.limiter.reset()
    panel_limiter.reset()
    app.dependency_overrides[get_session] = _session
    with TestClient(app, base_url="https://painel.test") as c:
        yield c
    app.dependency_overrides.clear()


def new_token(session_factory, name="iPhone de teste", **kw) -> tuple[int, str]:
    with session_factory() as s:
        row, raw = upload_tokens.create(s, name)
        for k, v in kw.items():
            setattr(row, k, v)
        s.commit()
        return row.id, raw


def bearer(raw: str) -> dict:
    return {"Authorization": f"Bearer {raw}"}


def multipart_body(data: bytes, field: str = "file", extra: bool = True) -> bytes:
    parts = []
    if extra:
        parts.append(
            f'--{B}\r\nContent-Disposition: form-data; name="origem"\r\n\r\natalho\r\n'.encode()
        )
    parts.append(
        (
            f'--{B}\r\nContent-Disposition: form-data; name="{field}"; filename="c.zip"\r\n'
            "Content-Type: application/zip\r\n\r\n"
        ).encode()
        + data
        + b"\r\n"
    )
    parts.append(f"--{B}--\r\n".encode())
    return b"".join(parts)


def imports(sf) -> list[ChatImport]:
    with sf() as s:
        return list(s.scalars(select(ChatImport).order_by(ChatImport.id)))


# ---------------------------------------------------------------- token


@pytest.mark.db
def test_token_guardado_so_como_hash(session_factory):
    tid, raw = new_token(session_factory)
    assert raw.startswith(upload_tokens.PREFIX) and len(raw) > 40
    with session_factory() as s:
        row = s.get(UploadToken, tid)
        dump = " ".join(str(v) for v in vars(row).values())
        assert raw not in dump and row.token_hash != raw
        assert row.expires_at - row.created_at == timedelta(days=180)
        assert upload_tokens.verify(s, raw).id == tid


@pytest.mark.db
def test_painel_cria_mostra_uma_vez_e_revoga(web, session_factory):
    r = web.post("/painel/aparelhos", json={"nome": "iPhone da Dra."})
    assert r.status_code == 201
    raw, tid = r.json()["token"], r.json()["id"]
    page = web.get("/painel/aparelhos").text
    assert "iPhone da Dra." in page and raw not in page and "Ativo" in page
    assert web.post("/painel/aparelhos", json={"nome": ""}).status_code == 422
    assert web.post(f"/painel/aparelhos/{tid}/revogar").status_code == 200
    assert "Revogado" in web.get("/painel/aparelhos").text
    assert web.post(f"/painel/aparelhos/{tid}/revogar").status_code == 404
    with session_factory() as s:
        assert upload_tokens.verify(s, raw) is None


@pytest.mark.db
def test_aviso_de_vencimento(web, session_factory):
    soon = datetime.now(UTC) + timedelta(days=10)
    new_token(session_factory, "iPhone antigo", expires_at=soon)
    assert "Vence em breve" in web.get("/painel/aparelhos").text
    assert "iPhone antigo" in web.get("/painel/importar").text


@pytest.mark.db
@pytest.mark.parametrize("case", ["ausente", "errado", "revogado", "vencido", "sem_bearer"])
def test_token_invalido_401_sem_detalhes(api, session_factory, case):
    now = datetime.now(UTC)
    _, raw = new_token(
        session_factory,
        revoked_at=now if case == "revogado" else None,
        expires_at=now - timedelta(days=1) if case == "vencido" else now + timedelta(days=9),
    )
    headers = {
        "ausente": {},
        "errado": bearer(upload_tokens.PREFIX + "x" * 43),
        "revogado": bearer(raw),
        "vencido": bearer(raw),
        "sem_bearer": {"Authorization": raw},
    }[case]
    r = api.post(URL, content=android_zip(), headers=headers)
    assert r.status_code == 401 and r.text == "Não autorizado."
    assert imports(session_factory) == []


@pytest.mark.db
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/painel/importar"),
        ("get", "/painel/importar/estado?ids=1"),
        ("get", "/painel/contatos"),
        ("get", "/painel/aparelhos"),
        ("post", "/painel/aparelhos"),
        ("post", "/painel/importar/1/confirmar"),
        ("post", "/painel/importar/1/desfazer"),
        ("post", "/painel/importar"),
        ("get", URL),
    ],
)
def test_token_nao_abre_outras_rotas(api, session_factory, method, path):
    _, raw = new_token(session_factory)
    headers = {**bearer(raw), "Origin": "https://painel.test", "X-Requested-With": "painel"}
    r = getattr(api, method)(path, headers=headers)
    assert r.status_code in (401, 405)


# ---------------------------------------------------------------- envio


@pytest.mark.db
def test_telefone_conhecido_importa_na_hora(api, session_factory):
    cid = add_contact(session_factory)
    tid, raw = new_token(session_factory)
    r = api.post(URL, content=android_zip(), headers=bearer(raw))
    assert r.status_code == 201
    assert r.text == f"Conversa associada a CLI-{cid:04d}: 6 mensagens novas."
    (item,) = imports(session_factory)
    assert item.status == ChatImportStatus.DONE and item.channel == "shortcut"
    assert item.upload_token_id == tid and item.associated_by == "phone"
    with session_factory() as s:
        assert s.get(UploadToken, tid).last_used_at is not None


@pytest.mark.db
def test_conversa_nova_aguarda_e_nao_chama_ia(api, session_factory, monkeypatch):
    from app.services.classification import service as classification

    def no_ai(*a, **k):
        raise AssertionError("IA chamada antes da confirmação")

    monkeypatch.setattr(classification, "classify", no_ai)
    _, raw = new_token(session_factory)
    r = api.post(URL, content=android_named_zip(lines(6)), headers=bearer(raw))
    assert r.status_code == 201 and r.text == "Recebido. Abra o painel para conferir."
    (item,) = imports(session_factory)
    assert item.status == ChatImportStatus.AWAITING_CONFIRMATION
    from app.services.chat_import.service import process_imports
    from app.services.pipeline import run_requested

    process_imports(session_factory)
    assert run_requested(session_factory).contacts == 0
    with session_factory() as s:
        assert s.scalar(select(Message)) is None


@pytest.mark.db
def test_multipart_sem_arquivo_temporario(api, session_factory, monkeypatch):
    add_contact(session_factory)
    _, raw = new_token(session_factory)

    def boom(*a, **k):
        raise AssertionError("arquivo temporário criado")

    for name in ("SpooledTemporaryFile", "NamedTemporaryFile", "TemporaryFile", "mkstemp"):
        monkeypatch.setattr(tempfile, name, boom)
    r = api.post(
        URL,
        content=multipart_body(android_zip()),
        headers={**bearer(raw), "Content-Type": f"multipart/form-data; boundary={B}"},
    )
    assert r.status_code == 201 and "6 mensagens novas" in r.text


@pytest.mark.db
def test_multipart_sem_campo_file(api, session_factory, media_dir):
    _, raw = new_token(session_factory)
    r = api.post(
        URL,
        content=multipart_body(android_zip(), field="arquivo"),
        headers={**bearer(raw), "Content-Type": f"multipart/form-data; boundary={B}"},
    )
    assert r.status_code == 422 and '"file"' in r.text
    assert list((media_dir / "imports").iterdir()) == []


@pytest.mark.db
def test_arquivo_invalido_responde_em_portugues(api, session_factory, media_dir):
    _, raw = new_token(session_factory)
    r = api.post(URL, content=b"nao e zip", headers=bearer(raw))
    assert r.status_code == 422 and r.text == "O arquivo não é um zip válido."
    assert list((media_dir / "imports").iterdir()) == []


@pytest.mark.db
def test_limite_de_envios_por_token(api, session_factory, monkeypatch):
    monkeypatch.setenv("UPLOAD_TOKEN_MAX_PER_HOUR", "1")
    get_settings.cache_clear()
    _, raw = new_token(session_factory)
    _, other = new_token(session_factory, "outro")
    assert api.post(URL, content=b"x", headers=bearer(raw)).status_code == 422
    assert api.post(URL, content=b"x", headers=bearer(raw)).status_code == 429
    assert api.post(URL, content=b"x", headers=bearer(other)).status_code == 422


@pytest.mark.db
def test_bloqueado_recusado_e_apagado(api, session_factory, media_dir):
    add_contact(session_factory, excluded=True)
    _, raw = new_token(session_factory)
    r = api.post(URL, content=android_zip(), headers=bearer(raw))
    assert r.status_code == 422 and "lista de exclusão" in r.text
    assert list((media_dir / "imports").iterdir()) == []


@pytest.mark.db
def test_alias_importa_sozinho_pelo_atalho(api, web, session_factory):
    from app.services.chat_import.service import process_imports

    cid = add_contact(session_factory, saved_name=ANA)
    iid = web.post("/painel/importar", content=android_named_zip(lines(10))).json()["id"]
    assert (
        web.post(
            f"/painel/importar/{iid}/confirmar", json={"contact_id": cid, "author_index": 0}
        ).status_code
        == 200
    )
    process_imports(session_factory)
    _, raw = new_token(session_factory)
    r = api.post(URL, content=android_named_zip(lines(14)), headers=bearer(raw))
    assert r.status_code == 201
    assert r.text.startswith(f"Conversa associada a CLI-{cid:04d}: 4 mensagens novas desde ")


@pytest.mark.db
def test_desfazer_importacao_do_atalho(api, web, session_factory):
    add_contact(session_factory)
    _, raw = new_token(session_factory)
    api.post(URL, content=android_zip(), headers=bearer(raw))
    (item,) = imports(session_factory)
    assert "Desfazer" in web.get("/painel/importar").text
    r = web.post(f"/painel/importar/{item.id}/desfazer")
    assert r.status_code == 200 and r.json()["removidas"] == 6
    with session_factory() as s:
        assert s.scalar(select(Message)) is None


@pytest.mark.db
def test_nenhum_log_com_token_nome_ou_conteudo(api, session_factory, caplog):
    caplog.set_level(logging.DEBUG)
    add_contact(session_factory)
    _, raw = new_token(session_factory)
    api.post(URL, content=android_zip(), headers=bearer(raw))
    api.post(URL, content=android_named_zip(lines(4)), headers=bearer(raw))
    api.post(URL, content=b"x", headers=bearer(raw + "errado"))
    joined = caplog.text + " ".join(str(vars(r)) for r in caplog.records)
    for secret in (raw, raw[len(upload_tokens.PREFIX) :], ANA, FONE, WA, DRA, "Bom dia",
                   "ficticia numero", "Conversa do WhatsApp"):  # fmt: skip
        assert secret not in joined
    with session_factory() as s:
        # O token também não fica em nenhuma coluna de texto do banco.
        rows = s.execute(text("SELECT * FROM upload_tokens")).all()
        assert raw not in str(rows)
        assert s.scalar(select(Contact.id)) is not None


# ---------------------------------------------------------------- parser multipart


def _collect(body: bytes, sizes) -> bytes:
    out = bytearray()
    ex = FileExtractor(B.encode(), out.extend)
    pos = 0
    for size in sizes:
        ex.feed(body[pos : pos + size])
        pos += size
    ex.feed(body[pos:])
    ex.close()
    return bytes(out)


@pytest.mark.parametrize("seed", range(20))
def test_multipart_em_pedacos_aleatorios(seed):
    rng = random.Random(seed)  # noqa: S311 - só fatia o corpo do teste
    data = bytes(rng.randrange(256) for _ in range(5000)) + b"\r\n--" + B[:10].encode()
    body = multipart_body(data)
    sizes = [rng.randint(1, 97) for _ in range(len(body) // 20)]
    assert _collect(body, sizes) == data


def test_multipart_um_byte_por_vez():
    data = b"PK\x03\x04 conteudo ficticio \r\n-- quase limite"
    body = multipart_body(data)
    assert _collect(body, [1] * len(body)) == data


@pytest.mark.parametrize(
    "body",
    [
        b"sem delimitador nenhum",
        f'--{B}\r\nContent-Disposition: form-data; name="file"\r\n\r\nsem fim'.encode(),
        f"--{B}--\r\n".encode(),
    ],
)
def test_multipart_malformado(body):
    ex = FileExtractor(B.encode(), lambda _d: None)
    with pytest.raises(ImportRefusedError):
        ex.feed(body)
        ex.close()


def test_multipart_dois_arquivos_recusado():
    one = multipart_body(b"a", extra=False)[: -len(f"--{B}--\r\n")]
    body = one + one + f"--{B}--\r\n".encode()
    with pytest.raises(ImportRefusedError, match="uma conversa por vez"):
        _collect(body, [])


def test_boundary_com_aspas_e_invalido():
    assert boundary_of('multipart/form-data; boundary="abc def"') == b"abc def"
    with pytest.raises(ImportRefusedError):
        boundary_of("multipart/form-data")
