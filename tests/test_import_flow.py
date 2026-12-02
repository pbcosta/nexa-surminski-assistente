"""Importação com banco: associação, deduplicação, mídia, telas e limpeza."""

import hashlib
import logging
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import panel_auth
from app.core.db import get_session
from app.domain.models import (
    ChatImport,
    ChatImportStatus,
    Contact,
    ContactClassification,
    Media,
    MediaStatus,
    Message,
    MessageDirection,
    MessageOrigin,
    SystemAlert,
)
from app.main import app
from app.services.chat_import import importer, service, staging
from app.services.chat_import.errors import ImportRefusedError
from app.services.media import storage
from app.services.media.processor import process_ready
from app.services.whatsapp.ingest import apply, create_alert
from app.services.whatsapp.normalize import (
    MediaRef,
    MessageRevoke,
    MessageUpsert,
    NormalizeResult,
)
from tests.export_helpers import (
    ANDROID,
    AUDIO,
    DRA,
    FONE,
    WA,
    add_contact,
    add_message,
    android_zip,
    ios_zip,
    stage,
    utc,
)

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("media_dir")]
CLS = ContactClassification


def create(sf, data: bytes) -> ChatImport:
    with sf() as s:
        return service.create_import(s, stage(data))


def run(sf, data: bytes) -> ChatImport:
    item = create(sf, data)
    assert item.status == ChatImportStatus.QUEUED
    service.process_imports(sf)
    return get_import(sf, item.id)


def get_import(sf, import_id) -> ChatImport:
    with sf() as s:
        return s.get(ChatImport, import_id)


def messages(sf) -> list[Message]:
    with sf() as s:
        return list(s.scalars(select(Message).order_by(Message.sent_at, Message.id)))


def medias(sf) -> list[Media]:
    with sf() as s:
        return list(s.scalars(select(Media).order_by(Media.id)))


def staged_files(media_dir):
    root = media_dir / "imports"
    return list(root.iterdir()) if root.exists() else []


def txt(*lines: str) -> bytes:
    return android_zip("\n".join(lines), media=False)


# ---------------------------------------------------------------- importação básica


def test_android_completo(session_factory, media_dir, caplog):
    cid = add_contact(session_factory)
    caplog.set_level(logging.DEBUG)
    item = run(session_factory, android_zip())
    assert item.status == ChatImportStatus.DONE
    assert (item.n_new, item.n_duplicate, item.n_media) == (6, 0, 1)
    msgs = messages(session_factory)
    assert [m.origin for m in msgs] == [MessageOrigin.EXPORT] * 6
    assert {m.contact_id for m in msgs} == {cid}
    assert msgs[0].direction == MessageDirection.IN
    assert [m.text for m in msgs if m.direction == MessageDirection.OUT] == [
        "ok", "ok", "combinado",
    ]  # fmt: skip
    audio, hidden = medias(session_factory)
    assert audio.status == MediaStatus.DOWNLOADED and audio.mime_type == "audio/ogg"
    assert storage.read_decrypted(audio.storage_path) == AUDIO
    assert hidden.status == MediaStatus.UNAVAILABLE
    # zip apagado e dados pessoais da importação limpos
    assert staged_files(media_dir) == []
    assert item.storage_path is None and item.authors is None and item.title is None
    for secret in ("Bom dia", "combinado", FONE, WA, DRA):
        assert secret not in caplog.text


def test_ios_completo(session_factory):
    add_contact(session_factory)
    item = run(session_factory, ios_zip())
    assert (item.n_new, item.n_media) == (5, 1)
    assert messages(session_factory)[0].sent_at == utc(9, 1, 10)


def test_midia_chega_ao_processador(session_factory, monkeypatch):
    from app.services.media import processor
    from app.services.transcription.audio import TranscriptionResult

    add_contact(session_factory)
    run(session_factory, android_zip())
    monkeypatch.setattr(
        processor, "transcribe", lambda *a, **k: TranscriptionResult("fala fictícia", 2.0, 1)
    )
    assert process_ready(session_factory).processed == 1
    assert medias(session_factory)[0].extracted_text == "fala fictícia"


def test_contato_sem_classificacao_aguarda(session_factory):
    add_contact(session_factory, classification=CLS.UNKNOWN)
    run(session_factory, android_zip())
    assert medias(session_factory)[0].status == MediaStatus.AWAITING_CLASSIFICATION
    with session_factory() as s:
        assert s.scalar(select(Contact)).classification == CLS.UNKNOWN


def test_figurinha_nao_e_guardada(session_factory):
    from tests.export_helpers import make_zip

    add_contact(session_factory)
    run(
        session_factory,
        make_zip(
            {
                "_chat.txt": f"10/03/2026 09:00 - {FONE}: STK-1.webp (arquivo anexado)",
                "STK-1.webp": b"figurinha",
            }
        ),
    )
    (m,) = medias(session_factory)
    assert m.status == MediaStatus.SKIPPED and m.storage_path is None


# ---------------------------------------------------------------- associação


def test_telefone_com_e_sem_nono_digito(session_factory):
    add_contact(session_factory, wa="555111110000")
    assert create(session_factory, android_zip()).status == ChatImportStatus.QUEUED


def test_telefone_ambiguo_pede_confirmacao(session_factory):
    add_contact(session_factory, wa="555111110000")
    add_contact(session_factory)
    item = create(session_factory, android_zip())
    assert item.status == ChatImportStatus.AWAITING_CONFIRMATION
    with session_factory() as s:
        assert len(service.suggestions(s, item)) == 2


NOMEADO = ANDROID.replace(FONE, "Ana Exemplo")


def test_nome_identico_e_unico_so_sugere(session_factory):
    cid = add_contact(session_factory, saved_name="Ana Exemplo")
    item = create(session_factory, android_zip(NOMEADO, "Ana Exemplo"))
    assert item.status == ChatImportStatus.AWAITING_CONFIRMATION
    assert item.contact_id is None
    service.process_imports(session_factory)
    assert messages(session_factory) == []  # nada entra sem confirmação
    with session_factory() as s:
        service.confirm(s, item.id, cid, author_index=0)
    service.process_imports(session_factory)
    assert get_import(session_factory, item.id).n_new == 6
    assert messages(session_factory)[0].direction == MessageDirection.IN


def test_homonimos_nao_se_misturam(session_factory):
    a = add_contact(session_factory, saved_name="Ana Exemplo")
    b = add_contact(session_factory, wa="5551922220000", saved_name="ana exemplo")
    item = create(session_factory, android_zip(NOMEADO, "Ana Exemplo"))
    with session_factory() as s:
        assert {x.contact_id for x in service.suggestions(s, item)} == {a, b}
        service.confirm(s, item.id, b, author_index=0)
    service.process_imports(session_factory)
    assert {m.contact_id for m in messages(session_factory)} == {b}


def test_contato_fora_das_sugestoes_e_recusado(session_factory):
    add_contact(session_factory, saved_name="Ana Exemplo")
    other = add_contact(session_factory, wa="5551922220000", saved_name="Zeca")
    item = create(session_factory, android_zip(NOMEADO, "Ana Exemplo"))
    with session_factory() as s, pytest.raises(ImportRefusedError):
        service.confirm(s, item.id, other, author_index=0)


@pytest.mark.parametrize("choice,expected", [(None, CLS.UNKNOWN), ("client", CLS.CLIENT)])
def test_contato_novo_exige_confirmacao(session_factory, choice, expected):
    item = create(session_factory, android_zip())
    assert item.status == ChatImportStatus.AWAITING_CONFIRMATION
    assert item.new_phone == WA
    with session_factory() as s:
        service.confirm(s, item.id, None, 0, choice)
    service.process_imports(session_factory)
    with session_factory() as s:
        assert s.scalar(select(Contact)).classification == expected


def test_telefone_digitado_mostra_contato_antes(session_factory):
    cid = add_contact(session_factory)
    item = create(session_factory, android_zip(NOMEADO, "Ana Exemplo"))
    with session_factory() as s, pytest.raises(ImportRefusedError):
        service.set_phone(s, item.id, "abc")
    with session_factory() as s:
        service.set_phone(s, item.id, "(51) 91111-0000")
    item = get_import(session_factory, item.id)
    assert item.status == ChatImportStatus.AWAITING_CONFIRMATION
    with session_factory() as s:
        assert [x.contact_id for x in service.suggestions(s, item)] == [cid]


@pytest.mark.parametrize("kw", [{"excluded": True}, {"classification": CLS.PERSONAL}])
def test_bloqueado_recusa_e_apaga(session_factory, media_dir, kw):
    add_contact(session_factory, **kw)
    with pytest.raises(ImportRefusedError):
        create(session_factory, android_zip())
    assert staged_files(media_dir) == []
    # pelo telefone digitado
    item = create(session_factory, android_zip(NOMEADO, "Ana Exemplo"))
    with session_factory() as s, pytest.raises(ImportRefusedError):
        service.set_phone(s, item.id, FONE)
    assert get_import(session_factory, item.id).status == ChatImportStatus.CANCELLED
    assert staged_files(media_dir) == []


def test_bloqueado_depois_da_fila(session_factory, media_dir):
    cid = add_contact(session_factory)
    item = create(session_factory, android_zip())
    with session_factory() as s:
        s.get(Contact, cid).excluded = True
        s.commit()
    service.process_imports(session_factory)
    assert get_import(session_factory, item.id).status == ChatImportStatus.FAILED
    assert messages(session_factory) == [] and staged_files(media_dir) == []


def test_nao_altera_classificacao_existente(session_factory):
    cid = add_contact(session_factory, saved_name="Ana Exemplo", classification=CLS.LEAD)
    item = create(session_factory, android_zip(NOMEADO, "Ana Exemplo"))
    with session_factory() as s:
        service.confirm(s, item.id, cid, 0, "client")
        assert s.get(Contact, cid).classification == CLS.LEAD


# ---------------------------------------------------------------- deduplicação


def test_reimportar_nao_duplica(session_factory):
    add_contact(session_factory)
    run(session_factory, android_zip())
    item = run(session_factory, android_zip())
    assert (item.n_new, item.n_duplicate, item.n_media) == (0, 6, 0)
    assert len(messages(session_factory)) == 6 and len(medias(session_factory)) == 2


def test_segundo_export_preenche_midia_do_primeiro(session_factory):
    add_contact(session_factory)
    run(session_factory, android_zip(media=False))
    item = run(session_factory, android_zip())
    assert (item.n_new, item.n_media) == (0, 1)
    assert medias(session_factory)[0].status == MediaStatus.DOWNLOADED


def test_history_antes_preserva_wamid_e_conta_repetidas(session_factory):
    cid = add_contact(session_factory)
    add_message(session_factory, cid, utc(9, 2, 10), "OK", out=True, wamid="wamid.real")
    item = run(
        session_factory,
        txt(f"10/03/2026 09:02 - {DRA}: ok", f"10/03/2026 09:02 - {DRA}: ok",
            f"10/03/2026 09:01 - {FONE}: oi"),
    )  # fmt: skip
    assert (item.n_new, item.n_duplicate) == (2, 1)
    real = next(m for m in messages(session_factory) if m.wamid == "wamid.real")
    assert real.origin == MessageOrigin.HISTORY and real.sent_at == utc(9, 2, 10)


@pytest.mark.parametrize("sec,dup", [(60, 1), (61, 0)])
def test_janela_de_um_minuto(session_factory, sec, dup):
    cid = add_contact(session_factory)
    add_message(session_factory, cid, utc(9, 0) + timedelta(seconds=sec), "oi")
    item = run(session_factory, txt(f"10/03/2026 09:00 - {FONE}: oi"))
    assert item.n_duplicate == dup


def test_direcao_diferente_nao_casa(session_factory):
    cid = add_contact(session_factory)
    add_message(session_factory, cid, utc(9, 0), "oi", out=True)
    assert run(session_factory, txt(f"10/03/2026 09:00 - {FONE}: oi")).n_new == 1


def test_editada_compara_original_e_nao_sobrescreve(session_factory):
    cid = add_contact(session_factory)
    add_message(
        session_factory, cid, utc(9, 0), "novo", original_text="antigo", edited_at=utc(9, 5)
    )
    assert run(session_factory, txt(f"10/03/2026 09:00 - {FONE}: antigo")).n_new == 0
    assert messages(session_factory)[0].text == "novo"


def test_apagada_nao_volta(session_factory):
    cid = add_contact(session_factory)
    add_message(session_factory, cid, utc(9, 0, 5), None, deleted_at=utc(9, 9))
    add_message(
        session_factory, cid, utc(9, 3, 5), None, mtype="audio", deleted_at=utc(9, 9),
        media={"status": MediaStatus.PURGED},
    )  # fmt: skip
    item = run(session_factory, android_zip(
        f"10/03/2026 09:00 - {FONE}: segredo retirado\n"
        f"10/03/2026 09:03 - {FONE}: PTT-20260310-WA0001.opus (arquivo anexado)\n"
    ))  # fmt: skip
    assert item.n_new == 0
    assert all(m.text is None for m in messages(session_factory))
    assert medias(session_factory)[0].storage_path is None


def test_marcador_de_apagada_ocupa_a_mensagem_apagada(session_factory):
    cid = add_contact(session_factory)
    add_message(session_factory, cid, utc(9, 0, 5), None, deleted_at=utc(9, 9))
    item = run(
        session_factory,
        txt(f"10/03/2026 09:00 - {FONE}: só no export",
            f"10/03/2026 09:00 - {FONE}: Mensagem apagada"),
    )  # fmt: skip
    assert item.n_new == 1


@pytest.mark.parametrize(
    "mtype,status", [("media_placeholder", "unavailable"), ("audio", "failed")]
)
def test_preenche_midia_ausente(session_factory, mtype, status):
    cid = add_contact(session_factory)
    add_message(
        session_factory, cid, utc(9, 3, 20), mtype=mtype, media={"status": MediaStatus(status)}
    )
    mid = medias(session_factory)[0].id
    with session_factory() as s:
        create_alert(s, f"media_download_failed:{mid}", "technical", "teste")
        s.commit()
    item = run(session_factory, android_zip())
    assert (item.n_new, item.n_duplicate, item.n_media) == (5, 1, 1)
    m = medias(session_factory)[0]
    assert m.id == mid and m.status == MediaStatus.DOWNLOADED and m.attempts == 0
    assert next(x for x in messages(session_factory) if x.id == m.message_id).type == "audio"
    if status == "failed":
        with session_factory() as s:
            assert s.scalar(select(SystemAlert)).resolved_at is not None


@pytest.mark.parametrize("status", ["pending", "purged", "processed"])
def test_midia_existente_nao_e_tocada(session_factory, status):
    cid = add_contact(session_factory)
    add_message(
        session_factory, cid, utc(9, 3, 20), mtype="audio", media={"status": MediaStatus(status)}
    )
    assert run(session_factory, android_zip()).n_media == 0
    assert medias(session_factory)[0].status == MediaStatus(status)


def test_hash_do_arquivo_separa_e_une(session_factory):
    cid = add_contact(session_factory)
    other = {"status": MediaStatus.PROCESSED, "file_sha256": "0" * 64}
    same = {
        "status": MediaStatus.PROCESSED,
        "file_sha256": hashlib.sha256(AUDIO).hexdigest(),
    }
    add_message(session_factory, cid, utc(9, 3, 1), mtype="audio", media=other, wamid="a")
    add_message(session_factory, cid, utc(9, 3, 30), mtype="audio", media=same, wamid="b")
    item = run(
        session_factory,
        android_zip(f"10/03/2026 09:03 - {FONE}: PTT-20260310-WA0001.opus (arquivo anexado)"),
    )
    assert (item.n_new, item.n_duplicate, item.n_media) == (0, 1, 0)


# ------------------------------------------------ ordem inversa: export → history


def ingest(sf, *items):
    with sf() as s:
        stats = apply(s, NormalizeResult(items=list(items)), None)
        s.commit()
        return stats


def upsert(wamid, at, text=None, out=False, mtype="text", media=None):
    return MessageUpsert(
        wamid=wamid,
        wa_id=WA,
        direction=MessageDirection.OUT if out else MessageDirection.IN,
        origin=MessageOrigin.HISTORY,
        type=mtype,
        text=text,
        sent_at=at,
        media=media,
    )


def test_history_depois_adota_wamid(session_factory):
    add_contact(session_factory)
    run(session_factory, android_zip())
    first = upsert("wamid.1", utc(9, 1, 33), "Bom dia\nsegunda linha")
    assert ingest(session_factory, first)["adopted_export"] == 1
    assert ingest(session_factory, first)["duplicate"] == 1
    # dois "ok" reais: cada um adota um; o terceiro é novo
    stats = ingest(
        session_factory,
        *[upsert(f"wamid.ok{i}", utc(9, 2, 10 + i), "ok", out=True) for i in range(3)],
    )
    assert (stats["adopted_export"], stats["message"]) == (2, 1)
    assert len(messages(session_factory)) == 7
    # remoção futura encontra a mensagem
    ingest(session_factory, MessageRevoke("wamid.1", WA, utc(10, 0)))
    m = next(m for m in messages(session_factory) if m.wamid == "wamid.1")
    assert m.text is None and m.deleted_at and m.sent_at == utc(9, 1, 33)
    # e o export antigo não traz o conteúdo de volta
    assert run(session_factory, android_zip()).n_new == 0


def test_history_depois_preserva_midia_importada(session_factory):
    add_contact(session_factory)
    run(session_factory, android_zip())
    stats = ingest(
        session_factory,
        upsert("wamid.p", utc(9, 3, 9), mtype="media_placeholder", media=MediaRef(None)),
        upsert("wamid.q", utc(9, 4, 9), mtype="image", media=MediaRef("id-1", "image/jpeg")),
    )
    assert stats["adopted_export"] == 2
    audio, hidden = medias(session_factory)
    assert audio.status == MediaStatus.DOWNLOADED
    assert (hidden.status, hidden.wa_media_id) == (MediaStatus.PENDING, "id-1")
    assert next(m for m in messages(session_factory) if m.wamid == "wamid.p").type == "audio"
    assert next(m for m in messages(session_factory) if m.wamid == "wamid.q").type == "image"


# ---------------------------------------------------------------- falhas e limpeza


def test_falha_desfaz_tenta_de_novo_e_apaga(session_factory, media_dir, monkeypatch):
    add_contact(session_factory)
    item = create(session_factory, android_zip())
    real = importer._MediaWriter.fill

    def boom(self, *a):
        real(self, *a)
        raise RuntimeError("erro fictício")

    monkeypatch.setattr(importer._MediaWriter, "fill", boom)
    now = datetime.now(UTC)
    for n in range(1, 4):
        service.process_imports(session_factory, now=now)
        assert messages(session_factory) == []
        assert [p for p in media_dir.rglob("*.bin") if p.parent.name != "imports"] == []
        assert get_import(session_factory, item.id).attempts == n
        assert len(staged_files(media_dir)) == (1 if n < 3 else 0)
        now += timedelta(minutes=10)
    assert get_import(session_factory, item.id).status == ChatImportStatus.FAILED


def test_recupera_na_segunda_tentativa(session_factory, monkeypatch):
    add_contact(session_factory)
    item = create(session_factory, android_zip())
    with monkeypatch.context() as m:
        m.setattr(service, "import_chat", lambda *a: 1 / 0)
        assert service.process_imports(session_factory).retried == 1
    service.process_imports(session_factory, now=datetime.now(UTC) + timedelta(minutes=5))
    assert get_import(session_factory, item.id).status == ChatImportStatus.DONE


def test_confirmacao_esquecida_expira(session_factory, media_dir):
    item = create(session_factory, android_zip())
    service.process_imports(session_factory, now=datetime.now(UTC) + timedelta(hours=73))
    item = get_import(session_factory, item.id)
    assert item.status == ChatImportStatus.CANCELLED and item.new_phone is None
    assert staged_files(media_dir) == []


def test_arquivo_invalido_nao_deixa_rastro(session_factory, media_dir):
    with pytest.raises(ImportRefusedError):
        create(session_factory, b"nao e zip")
    assert staged_files(media_dir) == []
    with session_factory() as s:
        assert s.scalar(select(ChatImport)) is None


# ---------------------------------------------------------------- telas


@pytest.fixture
def web(session_factory, monkeypatch):
    monkeypatch.setenv("PANEL_USER", "dra")
    monkeypatch.setenv("PANEL_PASSWORD", "senha-ficticia-longa")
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


def test_tela_fluxo_completo(web, session_factory, media_dir):
    cid = add_contact(session_factory, saved_name="<b>Ana</b> Exemplo")
    text = ANDROID.replace(FONE, "<b>Ana</b> Exemplo")
    r = web.post("/painel/importar", content=android_zip(text, "Ana"))
    assert r.status_code == 201
    iid = r.json()["id"]
    page = web.get(f"/painel/importar/{iid}").text
    assert "&lt;b&gt;Ana" in page and "<b>Ana" not in page  # escapado
    assert "10/03/2026 09:01" in page and "7 mensagens" in page and WA in page
    assert "Aguardando confirmação" in web.get("/painel/importar").text
    ok = web.post(f"/painel/importar/{iid}/confirmar", json={"contact_id": cid, "author_index": 0})
    assert ok.status_code == 200
    service.process_imports(session_factory)
    assert "6 novas" in web.get(f"/painel/importar/{iid}").text
    again = web.post(
        f"/painel/importar/{iid}/confirmar", json={"contact_id": cid, "author_index": 0}
    )
    assert again.status_code == 422
    assert staged_files(media_dir) == []


def test_tela_recusas_e_cancelamento(web, session_factory, media_dir, monkeypatch):
    assert web.post("/painel/importar", content=b"lixo").status_code == 422
    iid = web.post("/painel/importar", content=android_zip()).json()["id"]
    assert web.post(f"/painel/importar/{iid}/telefone", json={"phone": "x"}).status_code == 422
    assert web.post(f"/painel/importar/{iid}/cancelar").status_code == 200
    assert web.get("/painel/importar/9999").status_code == 404
    assert web.get("/painel/arquivos/../../core/config.py").status_code == 404
    monkeypatch.setattr(staging.StagingWriter, "write", _too_large)
    assert web.post("/painel/importar", content=b"x").status_code == 413
    assert staged_files(media_dir) == []


def _too_large(self, chunk):
    from app.services.chat_import.errors import UploadTooLargeError

    raise UploadTooLargeError("grande")
