"""Carência, expurgo, lista de exclusão, eventos brutos e painel. Dados FICTÍCIOS."""

import json
import threading
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.core.crypto import hmac_digest
from app.domain.models import (
    AuditLog,
    Base,
    ChatImport,
    ChatImportStatus,
    Contact,
    ContactClassification,
    Media,
    MediaStatus,
    Message,
    RawEvent,
    SystemAlert,
)
from app.services.chat_import import service as imports
from app.services.chat_import.errors import ImportRefusedError
from app.services.classification import purge
from app.services.classification.purge import purge_contact, purge_due_contacts
from app.services.classification.service import classify_pending
from app.services.media import storage
from app.services.media.download import download_pending
from app.services.media.gating import sync_media_with_classification
from app.services.media.processor import process_ready
from app.services.whatsapp import ingest
from app.services.whatsapp.ingest import process_pending, store_raw_event
from app.services.whatsapp.raw_retention import purge_raw_events, scrub_blocked
from scripts.simulate_webhook import (
    BUSINESS,
    FAMILIA,
    PESSOAL,
    SUCESSOES,
    T0,
    dumps,
    echo,
    envelope,
    hist_msg,
    history_chunk,
    incoming,
    text_msg,
    thread,
)
from tests.classification_helpers import (
    NOW,
    WA,
    add_contact,
    add_lines,
    contact,
    count,
    dump_everything,
    fake,
    set_cls,
)
from tests.export_helpers import android_zip, stage
from tests.media_helpers import FakeProvider

pytestmark = pytest.mark.db
CLS = ContactClassification
MARK = "MARCADORPESSOAL"
NOME = "Prima Inventada"
P = PESSOAL["wa_id"]
P8 = P[:4] + P[5:]  # sem o nono dígito


def store(sf, payload):
    with sf() as s:
        return store_raw_event(s, dumps(payload), "meta_direct")


def feed(sf, *payloads):
    for p in payloads:
        store(sf, p)
    return process_pending(sf)


def events(sf):
    with sf() as s:
        return list(s.scalars(select(RawEvent).order_by(RawEvent.id)))


def by_wa(sf, wa) -> Contact | None:
    with sf() as s:
        return s.scalar(select(Contact).where(Contact.wa_id_hash == hmac_digest(wa)))


def texts(sf):
    with sf() as s:
        return [m.text for m in s.scalars(select(Message).order_by(Message.id))]


def grace(sf, cid, until=NOW + timedelta(hours=72)):
    set_cls(sf, cid, CLS.PERSONAL, purge_after=until)


def add_media(sf, cid, status, data=b"dados ficticios", **kw):
    with sf() as s:
        m = s.scalar(select(Message).where(Message.contact_id == cid))
        path = storage.save_encrypted(data) if data else None
        s.add(Media(message_id=m.id, status=status, storage_path=path, **kw))
        s.commit()
    return path


def keep_payload(monkeypatch, hours):
    monkeypatch.setenv("RAW_EVENT_PAYLOAD_RETENTION_HOURS", str(hours))
    get_settings.cache_clear()


def assert_gone(engine, media_dir, *secrets):
    everything = dump_everything(engine, media_dir)
    for secret in secrets:
        assert secret not in everything, secret


def lote_misto():
    return history_chunk(
        0,
        1,
        50,
        [
            thread(FAMILIA, [hist_msg("m1", FAMILIA["wa_id"], 0, "Renda do pai")]),
            thread(
                PESSOAL,
                [hist_msg("m2", P, 10, f"{MARK} 1"), hist_msg("m3", BUSINESS, 20, f"{MARK} 2")],
            ),
            thread(SUCESSOES, [hist_msg("m4", SUCESSOES["wa_id"], 30, "Certidão pronta")]),
        ],
    )


# ---------------------------------------------------------------- carência


def test_carencia_nada_processa_nem_apaga(session_factory, media_dir):
    cid = add_contact(session_factory)
    baixada = add_media(session_factory, cid, MediaStatus.DOWNLOADED, mime_type="audio/ogg")
    add_media(session_factory, cid, MediaStatus.PENDING, data=None, wa_media_id="M1")
    grace(session_factory, cid)
    provider = FakeProvider()
    assert download_pending(session_factory, provider=provider, now=NOW).purged == 0
    report = process_ready(session_factory, now=NOW)
    assert provider.calls == [] and not any(vars(report).values())
    assert sync_media_with_classification(session_factory, NOW).purged == 0
    assert purge_due_contacts(session_factory, NOW + timedelta(hours=71, minutes=59)) == 0
    assert (media_dir / baixada).exists() and count(session_factory, "messages") == 3
    assert purge_due_contacts(session_factory, NOW + timedelta(hours=72)) == 1
    assert count(session_factory, "messages") == 0 and count(session_factory, "media") == 0
    assert not list(media_dir.rglob("*.bin"))


def test_midia_em_carencia_nao_trava_a_fila(session_factory, media_dir):
    cid = add_contact(session_factory)
    add_media(session_factory, cid, MediaStatus.PENDING, data=None, wa_media_id="M1")
    other = add_contact(session_factory, wa="5551922220000", classification=CLS.CLIENT)
    add_media(session_factory, other, MediaStatus.PENDING, data=None, wa_media_id="M2")
    grace(session_factory, cid)
    provider = FakeProvider()
    assert download_pending(session_factory, provider=provider, now=NOW).downloaded == 1
    assert provider.calls == ["M2"]


def test_carencia_descarta_novas_e_aplica_remocao(session_factory):
    feed(session_factory, incoming(PESSOAL, [text_msg("p1", f"{MARK} um", 0)]))
    grace(session_factory, by_wa(session_factory, P).id, datetime.now(UTC) + timedelta(hours=72))
    revoke = {
        "id": "wamid.R",
        "timestamp": str(T0 + 100),
        "type": "revoke",
        "revoke": {"original_message_id": "wamid.FICTICIO.p1"},
    }
    edit = {
        "id": "wamid.E",
        "timestamp": str(T0 + 50),
        "type": "edit",
        "edit": {
            "original_message_id": "wamid.FICTICIO.p1",
            "message": {"type": "text", "text": {"body": f"{MARK} editada"}},
        },
    }
    feed(
        session_factory,
        incoming(PESSOAL, [text_msg("p2", f"{MARK} dois", 10)]),
        echo(PESSOAL, [text_msg("p3", f"{MARK} tres", 20)]),
        incoming(PESSOAL, [edit]),
    )
    assert texts(session_factory) == [f"{MARK} um"]
    feed(session_factory, incoming(PESSOAL, [revoke]))
    assert texts(session_factory) == [None]
    assert all(e.payload is None and e.processed for e in events(session_factory))


def test_zip_em_carencia_e_recusado(session_factory, media_dir):
    cid = add_contact(session_factory)
    grace(session_factory, cid)
    with session_factory() as s, pytest.raises(ImportRefusedError):
        imports.create_import(s, stage(android_zip()))


# ---------------------------------------------------------------- expurgo


def test_depois_da_exclusao_nada_sobra(session_factory, media_dir, pg_engine, monkeypatch):
    keep_payload(monkeypatch, 72)  # pior caso: payloads guardados
    agenda = envelope(
        "smb_app_state_sync",
        {
            "state_sync": [
                {
                    "type": "contact",
                    "action": "add",
                    "contact": {"full_name": NOME, "phone_number": P},
                    "metadata": {"timestamp": str(T0 + 0)},
                }
            ]
        },
    )
    feed(session_factory, incoming(PESSOAL, [text_msg("p1", MARK, 0)]), lote_misto(), agenda)
    cid = by_wa(session_factory, P).id
    add_media(
        session_factory,
        cid,
        MediaStatus.PROCESSED,
        MARK.encode(),
        extracted_text=MARK,
        caption=MARK,
        filename=f"{MARK}.pdf",
        doc_description=MARK,
    )
    set_cls(session_factory, cid, CLS.UNCERTAIN, classification_reason=f"{NOME} {MARK}")
    # importação aguardando, que cita o contato só pelo nome
    chat = f"10/03/2026 09:01 - {NOME}: {MARK}\n10/03/2026 09:02 - Dra. Exemplo: ok\n"
    with session_factory() as s:
        item = imports.create_import(s, stage(android_zip(chat, NOME, media=False)))
        assert item.status == ChatImportStatus.AWAITING_CONFIRMATION
    assert MARK in dump_everything(pg_engine, media_dir)

    set_cls(session_factory, cid, CLS.UNCERTAIN, excluded=True)
    assert purge_due_contacts(session_factory) == 1
    assert_gone(pg_engine, media_dir, MARK, NOME, P, P8)
    c = contact(session_factory, cid)
    assert c.wa_id_hash == hmac_digest(P) and c.excluded and c.content_purged_at
    assert texts(session_factory) == ["Renda do pai", "Certidão pronta"]
    with session_factory() as s:
        assert s.scalar(select(ChatImport)).status == ChatImportStatus.CANCELLED
        assert [(a.action, a.contact_id) for a in s.scalars(select(AuditLog))] == [
            ("content_purged", cid)
        ]
    # mensagem futura é descartada pelo hash, sem deixar rastro
    feed(session_factory, incoming(PESSOAL, [text_msg("p9", f"{MARK} futura", 99)]), lote_misto())
    assert_gone(pg_engine, media_dir, MARK, NOME, P)
    assert purge_due_contacts(session_factory) == 0


def test_lote_misto_pessoal_ja_bloqueado(session_factory, media_dir, pg_engine, monkeypatch):
    keep_payload(monkeypatch, 72)
    add_contact(session_factory, wa=P, lines=[], excluded=True)
    purge_due_contacts(session_factory)
    store(session_factory, lote_misto())
    assert_gone(pg_engine, media_dir, MARK, P)  # nem antes de processar
    process_pending(session_factory)
    assert texts(session_factory) == ["Renda do pai", "Certidão pronta"]
    assert_gone(pg_engine, media_dir, MARK, P)
    assert store(session_factory, lote_misto())[1] is True  # reenvio idêntico


def test_lote_misto_pessoal_classificado_depois(session_factory, media_dir, pg_engine, monkeypatch):
    keep_payload(monkeypatch, 48)
    feed(session_factory, lote_misto())
    assert events(session_factory)[0].payload
    cid = by_wa(session_factory, P).id
    for other in (FAMILIA, SUCESSOES):
        set_cls(session_factory, by_wa(session_factory, other["wa_id"]).id, CLS.CLIENT)
    later = datetime.now(UTC) + timedelta(hours=25)
    assert classify_pending(session_factory, later, fake("pessoal")).personal == 1
    assert events(session_factory)[0].payload is None  # já na entrada da carência
    assert purge_due_contacts(session_factory, later + timedelta(hours=72)) == 1
    assert texts(session_factory) == ["Renda do pai", "Certidão pronta"]
    assert_gone(pg_engine, media_dir, MARK, P)
    assert contact(session_factory, cid).classification == CLS.PERSONAL


def test_lote_misto_com_falha(session_factory, media_dir, pg_engine, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(ingest, "apply", lambda *a, **k: 1 / 0)
        feed(session_factory, lote_misto())
    assert events(session_factory)[0].first_failed_at is not None
    cid = add_contact(session_factory, wa=P, lines=[f"in:{MARK}"], excluded=True)
    purge_due_contacts(session_factory)
    assert contact(session_factory, cid).content_purged_at
    assert_gone(pg_engine, media_dir, MARK, P)
    process_pending(session_factory, now=datetime.now(UTC) + timedelta(hours=1))
    assert texts(session_factory) == ["Renda do pai", "Certidão pronta"]


def test_formato_desconhecido_com_bloqueado_e_descartado(session_factory, media_dir, pg_engine):
    body = {
        "entry": [{"changes": [{"field": "messages", "value": {"messages": [{"from": P}, 7]}}]}]
    }
    body["entry"][0]["changes"][0]["value"]["x"] = MARK
    feed(session_factory, body)
    add_contact(session_factory, wa=P, lines=[], excluded=True)
    purge_due_contacts(session_factory)
    assert_gone(pg_engine, media_dir, MARK, P)
    with session_factory() as s:
        assert s.scalar(select(SystemAlert)).code.startswith("raw_event_unsafe:")


def test_edicao_depois_do_expurgo_nao_gera_alerta(session_factory):
    add_contact(session_factory, wa=P, lines=[], excluded=True)
    purge_due_contacts(session_factory)
    edit = {
        "id": "wamid.E",
        "timestamp": str(T0 + 50),
        "type": "edit",
        "edit": {"original_message_id": "wamid.X", "message": {"type": "text", "text": {}}},
    }
    feed(session_factory, incoming(PESSOAL, [edit]))
    e = events(session_factory)[0]
    assert e.processed and e.payload is None and count(session_factory, "system_alerts") == 0


@pytest.mark.parametrize("via", ["mensagem", "agenda"])
def test_corrida_gravacao_e_expurgo(session_factory, media_dir, pg_engine, monkeypatch, via):
    """O bloqueio e o expurgo acontecem enquanto a gravação espera a trava."""
    cid = add_contact(session_factory, wa=P, lines=[f"in:{MARK}"])
    real = ingest.lock_contact_messages
    fired = []

    def slow(session, contact_id):
        if not fired:
            fired.append(1)

            def other():
                set_cls(session_factory, cid, CLS.UNKNOWN, excluded=True)
                assert purge_contact(session_factory, cid)

            t = threading.Thread(target=other)
            t.start()
            t.join(10)
            assert not t.is_alive()
        real(session, contact_id)

    if via == "mensagem":
        payload = incoming(PESSOAL, [text_msg("p5", f"{MARK} nova", 5)])
    else:
        payload = envelope(
            "smb_app_state_sync",
            {
                "state_sync": [
                    {
                        "type": "contact",
                        "action": "add",
                        "contact": {"full_name": NOME, "phone_number": P},
                    }
                ]
            },
        )
    store(session_factory, payload)
    monkeypatch.setattr(ingest, "lock_contact_messages", slow)
    process_pending(session_factory)
    assert fired
    assert_gone(pg_engine, media_dir, MARK, NOME, P)


def test_importacao_reconfere_depois_da_trava(session_factory, media_dir):
    cid = add_contact(session_factory, lines=[])
    with session_factory() as s:
        item = imports.create_import(s, stage(android_zip()))
        assert item.status == ChatImportStatus.QUEUED
    from app.services.chat_import import importer

    real = importer.lock_and_check_blocked

    def late(session, c):
        set_cls(session_factory, cid, CLS.PERSONAL)
        return real(session, c)

    importer.lock_and_check_blocked = late
    try:
        imports.process_imports(session_factory)
    finally:
        importer.lock_and_check_blocked = real
    assert count(session_factory, "messages") == 0
    assert not list(media_dir.rglob("*.bin"))


def test_erro_num_contato_nao_impede_os_outros(session_factory, monkeypatch):
    a = add_contact(session_factory, excluded=True)
    b = add_contact(session_factory, wa=P, excluded=True)

    def step(session, c, now):
        if c.id == a:
            raise RuntimeError("falha fictícia")
        return []

    monkeypatch.setattr(purge, "PURGE_STEPS", [step, *purge.PURGE_STEPS])
    assert purge_due_contacts(session_factory) == 1
    assert contact(session_factory, a).content_purged_at is None
    assert contact(session_factory, b).content_purged_at


def test_toda_tabela_ligada_a_contato_tem_passo_de_expurgo():
    reached = {"contacts"}
    while True:
        new = {
            t.name
            for t in Base.metadata.tables.values()
            for fk in t.foreign_keys
            if fk.column.table.name in reached
        } - reached
        if not new:
            break
        reached |= new
    assert reached - {"contacts"} == purge.COVERED_TABLES


# ---------------------------------------------------------------- eventos brutos


def test_zero_horas_apaga_no_sucesso(session_factory):
    feed(session_factory, incoming(FAMILIA, [text_msg("f1", "oi", 0)]))
    e = events(session_factory)[0]
    assert e.processed and e.payload is None and len(e.payload_hash) == 64


def test_prazo_configuravel_e_ja_guardados(session_factory, monkeypatch):
    keep_payload(monkeypatch, 48)
    feed(session_factory, incoming(FAMILIA, [text_msg("f1", "oi", 0)]))
    done = events(session_factory)[0].processed_at
    assert purge_raw_events(session_factory, done + timedelta(hours=47)) == 0
    assert purge_raw_events(session_factory, done + timedelta(hours=48)) == 1
    # guardado por versão anterior, com prazo zero
    with session_factory() as s:
        s.add(RawEvent(payload="{}", payload_hash="x" * 64, processed=True))
        s.commit()
    keep_payload(monkeypatch, 0)
    assert purge_raw_events(session_factory) == 1


@pytest.mark.parametrize(
    "name", ["RAW_EVENT_PAYLOAD_RETENTION_HOURS", "PERSONAL_PURGE_GRACE_HOURS"]
)
def test_prazo_acima_de_72_e_recusado(monkeypatch, name):
    monkeypatch.setenv(name, "73")
    with pytest.raises(ValidationError):
        Settings()


def test_falha_mantem_ate_72h(session_factory, monkeypatch):
    monkeypatch.setattr(ingest, "apply", lambda *a, **k: 1 / 0)
    feed(session_factory, incoming(FAMILIA, [text_msg("f1", "oi", 0)]))
    first = events(session_factory)[0].first_failed_at
    process_pending(session_factory, now=first + timedelta(hours=1))
    assert events(session_factory)[0].first_failed_at == first  # não reinicia
    purge_raw_events(session_factory, first + timedelta(hours=71))
    assert events(session_factory)[0].payload
    purge_raw_events(session_factory, first + timedelta(hours=72))
    e = events(session_factory)[0]
    assert e.payload is None and not e.processed
    assert process_pending(session_factory, now=first + timedelta(days=9)).processed == 0
    with session_factory() as s:
        assert s.scalar(select(SystemAlert)).code == f"raw_event_expired:{e.id}"


def test_nao_tentado_nunca_vence(session_factory):
    store(session_factory, incoming(FAMILIA, [text_msg("f1", "oi", 0)]))
    purge_raw_events(session_factory, datetime.now(UTC) + timedelta(days=30))
    assert process_pending(session_factory).processed == 1
    assert texts(session_factory) == ["oi"]


def test_status_de_bloqueado_nao_e_guardado(session_factory, media_dir, pg_engine):
    add_contact(session_factory, wa=P, lines=[], excluded=True)
    purge_due_contacts(session_factory)
    store(
        session_factory,
        envelope("messages", {"statuses": [{"id": "wamid.S", "recipient_id": P}]}),
    )
    assert_gone(pg_engine, media_dir, P)


def test_varredura_preserva_evento_sem_bloqueado(session_factory):
    store(session_factory, lote_misto())
    assert scrub_blocked(session_factory) == 0
    assert len(json.loads(events(session_factory)[0].payload)["entry"]) == 1


# ---------------------------------------------------------------- painel


def removal(web, sf, cid, acao="exclude", **kw):
    with sf() as s:
        ids = s.scalars(select(Message.id).where(Message.contact_id == cid)).all()
    data = {
        "acao": acao,
        "ciente": True,
        "total": len(ids),
        "last_message_id": max(ids, default=0),
        **kw,
    }
    return web.post(f"/painel/contatos/{cid}/apagar", json=data)


def test_painel_lista_e_destaque(web, session_factory):
    a = add_contact(session_factory, saved_name="<b>Ana</b>")
    set_cls(session_factory, a, CLS.UNCERTAIN, classification_reason="assunto vago")
    b = add_contact(session_factory, wa=P, saved_name=NOME)
    grace(session_factory, b, datetime(2026, 12, 5, 15, 0, tzinfo=UTC))
    page = web.get("/painel/contatos").text
    assert "Serão apagados" in page and NOME in page and "05/12/2026 12:00" in page
    assert "Desfazer" in page and "Apagar agora" in page and "assunto vago" in page
    assert "&lt;b&gt;Ana" in page and "<b>Ana" not in page
    assert "Exclusão desfeita" not in page
    assert web.get("/painel/arquivos/contatos.js").status_code == 200


def test_painel_exige_login_e_origem(web, session_factory):
    cid = add_contact(session_factory)
    no_csrf = web.post(
        f"/painel/contatos/{cid}/classe", json={"classe": "client"}, headers={"Origin": "https://x"}
    )
    assert no_csrf.status_code == 403
    web.auth = None
    assert web.get("/painel/contatos").status_code == 401
    assert removal(web, session_factory, cid).status_code == 401


def test_painel_classe_manual(web, session_factory):
    cid = add_contact(session_factory, classification=CLS.UNCERTAIN)
    url = f"/painel/contatos/{cid}/classe"
    for value in ("personal", "unknown", "uncertain", "x"):
        assert web.post(url, json={"classe": value}).status_code == 422
    assert web.post(url, json={"classe": "client"}).status_code == 200
    c = contact(session_factory, cid)
    assert c.classification == CLS.CLIENT and c.classification_source == "manual"
    assert c.classified_up_to_message_id
    with session_factory() as s:
        log = s.scalar(select(AuditLog))
        assert (log.action, log.contact_id, log.actor) == ("class_client", cid, "dra")


@pytest.mark.parametrize("acao", ["personal", "exclude", "purge_now"])
def test_nada_se_apaga_sem_a_confirmacao(web, session_factory, acao):
    cid = add_contact(session_factory)
    if acao == "purge_now":
        grace(session_factory, cid, datetime.now(UTC) + timedelta(hours=72))
    url = f"/painel/contatos/{cid}/apagar"
    before = contact(session_factory, cid)
    for body in (
        {},
        {"acao": acao},
        {"acao": acao, "ciente": False, "total": 3, "last_message_id": 3},
        {"acao": acao, "ciente": True},
        {"acao": acao, "ciente": True, "total": 3},
    ):
        assert web.post(url, json=body).status_code == 422
    page = web.get(url, params={"acao": acao}).text  # abrir a tela não muda nada
    assert "Não tem volta" in page and "02/12/2026" in page and "<dd>3</dd>" in page and WA in page
    after = contact(session_factory, cid)
    assert (after.classification, after.excluded, after.purge_after) == (
        before.classification,
        before.excluded,
        before.purge_after,
    )
    assert purge_due_contacts(session_factory) == 0
    # com a confirmação, sem carência
    assert removal(web, session_factory, cid, acao).status_code == 200
    assert purge_due_contacts(session_factory) == 1
    assert count(session_factory, "messages") == 0


def test_conversa_mudou_pede_nova_confirmacao(web, session_factory):
    cid = add_contact(session_factory)
    with session_factory() as s:
        last = max(s.scalars(select(Message.id)))
    add_lines(session_factory, cid, "in:nova")
    r = removal(web, session_factory, cid, total=3, last_message_id=last)
    assert r.status_code == 409 and not contact(session_factory, cid).excluded


@pytest.mark.parametrize("acao", ["personal", "exclude"])
@pytest.mark.parametrize("kind", ["client", "lead", "ex", "safeguard"])
def test_cliente_de_verdade_exige_palavra(web, session_factory, monkeypatch, acao, kind):
    cid = add_contact(session_factory)
    if kind == "safeguard":
        monkeypatch.setattr(purge, "SAFEGUARDS", [lambda s, c: True])
    else:
        set_cls(session_factory, cid, CLS.LEAD if kind != "client" else CLS.CLIENT)
        if kind == "ex":
            set_cls(session_factory, cid, CLS.SUPPLIER_OTHER)
    page = web.get(f"/painel/contatos/{cid}/apagar", params={"acao": acao}).text
    assert "apagar_cliente" in page and "EXCLUIR" in page
    for word in (None, "", "excluir", "sim"):
        assert removal(web, session_factory, cid, acao, palavra=word).status_code == 422
    c = contact(session_factory, cid)
    assert not c.excluded and c.classification != CLS.PERSONAL
    assert removal(web, session_factory, cid, acao, palavra="EXCLUIR").status_code == 200


def test_desfazer(web, session_factory, media_dir):
    cid = add_contact(session_factory)
    path = add_media(session_factory, cid, MediaStatus.AWAITING_CLASSIFICATION)
    grace(session_factory, cid, datetime.now(UTC) + timedelta(hours=72))
    assert web.post(f"/painel/contatos/{cid}/desfazer").status_code == 200
    c = contact(session_factory, cid)
    assert c.classification == CLS.UNCERTAIN and c.purge_after is None
    assert c.classification_source == "manual"
    assert purge_due_contacts(session_factory, datetime.now(UTC) + timedelta(days=9)) == 0
    assert (media_dir / path).exists() and count(session_factory, "messages") == 3
    page = web.get("/painel/contatos?desfeito=true").text
    assert "não foram gravadas" in page and 'href="/painel/importar"' in page
    assert web.post(f"/painel/contatos/{cid}/desfazer").status_code == 409


def test_desfazer_depois_de_apagado(web, session_factory):
    cid = add_contact(session_factory)
    grace(session_factory, cid, NOW - timedelta(days=999))
    purge_due_contacts(session_factory)
    r = web.post(f"/painel/contatos/{cid}/desfazer")
    assert r.status_code == 409 and "já foi apagado" in r.json()["erro"]
    assert web.get(f"/painel/contatos/{cid}/apagar?acao=exclude").status_code == 404


@pytest.mark.parametrize("typed", ["(51) 94444-0000", "51 4444-0000", P])
def test_exclusao_por_telefone(web, session_factory, media_dir, pg_engine, typed):
    wa = "555144440000" if typed == "51 4444-0000" else P  # fixo não ganha nono dígito
    r = web.post("/painel/contatos/exclusao/incluir", json={"phone": typed})
    assert r.status_code == 200 and r.json()["contact_id"] is None
    for number in {wa, P8} if wa == P else {wa}:
        feed(
            session_factory, incoming({"wa_id": number, "name": NOME}, [text_msg(number, MARK, 1)])
        )
    assert_gone(pg_engine, media_dir, MARK, NOME, wa)
    assert web.get("/painel/contatos").status_code == 200
    assert web.post("/painel/contatos/exclusao/remover", json={"phone": typed}).status_code == 200
    feed(session_factory, incoming({"wa_id": wa, "name": "N"}, [text_msg("novo", "voltou", 2)]))
    assert texts(session_factory) == ["voltou"]
    again = web.post("/painel/contatos/exclusao/remover", json={"phone": typed})
    assert again.status_code == 404


def test_incluir_telefone_de_contato_existente_pede_confirmacao(web, session_factory):
    cid = add_contact(session_factory, wa="5551988880000")
    r = web.post("/painel/contatos/exclusao/incluir", json={"phone": "51 8888-0000"})
    assert r.json()["contact_id"] == cid and not contact(session_factory, cid).excluded
    assert web.post("/painel/contatos/exclusao/incluir", json={"phone": "x"}).status_code == 422
    assert removal(web, session_factory, cid).status_code == 200
    pending = web.post("/painel/contatos/exclusao/remover", json={"phone": "5551988880000"})
    assert pending.status_code == 409  # ainda apagando
    purge_due_contacts(session_factory)
    assert (
        web.post("/painel/contatos/exclusao/remover", json={"phone": "5551988880000"}).status_code
        == 200
    )


def test_importacao_classifica_contato_a_revisar(session_factory, media_dir):
    cid = add_contact(session_factory, lines=[], classification=CLS.UNCERTAIN, saved_name="Ana X")
    chat = "10/03/2026 09:01 - Ana X: oi\n10/03/2026 09:02 - Dra. Exemplo: ok\n"
    with session_factory() as s:
        item = imports.create_import(s, stage(android_zip(chat, "Ana X", media=False)))
    with session_factory() as s:
        imports.confirm(s, item.id, cid, 0, "lead")
    c = contact(session_factory, cid)
    assert c.classification == CLS.LEAD and c.classification_source == "manual"
