"""Gravação no banco e fila de eventos brutos (PostgreSQL). Somente dados FICTÍCIOS."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.crypto import hmac_digest
from app.domain.models import (
    Contact,
    ContactClassification,
    HistorySyncChunk,
    Media,
    MediaStatus,
    Message,
    MessageDirection,
    MessageOrigin,
    RawEvent,
    SystemAlert,
)
from app.services.whatsapp.ingest import MAX_ATTEMPTS, process_pending, store_raw_event
from scripts.simulate_webhook import dumps, scenarios

pytestmark = pytest.mark.db

CLIENTE_FAM = "5551911110000"
CLIENTE_TRA = "5551933330000"
PESSOAL = "5551944440000"


def feed(session_factory, *names: str, now: datetime | None = None):
    """Grava os cenários como eventos brutos e roda a fila."""
    sc = scenarios()
    with session_factory() as s:
        for name in names:
            store_raw_event(s, dumps(sc[name]), "meta_direct")
    return process_pending(session_factory, now=now)


def msg(s, wamid_slug: str) -> Message | None:
    return s.scalar(select(Message).where(Message.wamid == f"wamid.FICTICIO.{wamid_slug}"))


def contact(s, wa_id: str) -> Contact | None:
    return s.scalar(select(Contact).where(Contact.wa_id_hash == hmac_digest(wa_id)))


def count(s, model) -> int:
    return s.scalar(select(func.count()).select_from(model))


# ---------------------------------------------------------------- mensagens


def test_mensagem_recebida_cria_contato_e_mensagem(session_factory):
    report = feed(session_factory, "messages_text_familia")
    assert report.processed == 1
    with session_factory() as s:
        c = contact(s, CLIENTE_FAM)
        assert c.wa_id == CLIENTE_FAM and c.phone == CLIENTE_FAM
        assert c.profile_name == "Fulana de Teste"
        m = msg(s, "fam1")
        assert m.contact_id == c.id and m.origin == MessageOrigin.API
        assert m.direction == MessageDirection.IN and "pensão" in m.text
        ev = s.scalar(select(RawEvent))
        assert ev.processed and ev.processed_at and m.raw_event_id == ev.id


def test_midias_ficam_pendentes(session_factory):
    feed(
        session_factory,
        "messages_audio_familia",
        "messages_document_sucessoes",
        "messages_image_trabalhista",
    )
    with session_factory() as s:
        medias = s.scalars(select(Media)).all()
        assert len(medias) == 3
        assert {m.status for m in medias} == {MediaStatus.PENDING}
        assert {m.mime_type.split(";")[0] for m in medias} == {
            "audio/ogg",
            "application/pdf",
            "image/jpeg",
        }
        pdf = next(m for m in medias if m.mime_type == "application/pdf")
        assert pdf.filename == "certidao_obito_ficticia.pdf"


def test_echo_da_advogada(session_factory):
    feed(session_factory, "echo_text_trabalhista")
    with session_factory() as s:
        m = msg(s, "tra2")
        assert m.origin == MessageOrigin.APP_ECHO and m.direction == MessageDirection.OUT
        assert m.contact.wa_id == CLIENTE_TRA


def test_edicao_atualiza_e_preserva_original(session_factory):
    feed(session_factory, "messages_text_familia", "messages_edit_familia")
    with session_factory() as s:
        m = msg(s, "fam1")
        assert "R$ 5.000" in m.text and "R$ 4.000" in m.original_text
        assert m.edited_at is not None
        assert count(s, Message) == 1  # a edição não vira mensagem nova


def test_segunda_edicao_mantem_texto_original(session_factory):
    feed(session_factory, "messages_text_familia", "messages_edit_familia")
    sc = scenarios()
    payload = sc["messages_edit_familia"]
    edit = payload["entry"][0]["changes"][0]["value"]["messages"][0]
    edit["id"] = "wamid.FICTICIO.fam1-edit2"
    edit["edit"]["message"]["text"]["body"] = "Terceira versão fictícia."
    with session_factory() as s:
        store_raw_event(s, dumps(payload), "meta_direct")
    process_pending(session_factory)
    with session_factory() as s:
        m = msg(s, "fam1")
        assert m.text == "Terceira versão fictícia." and "R$ 4.000" in m.original_text


def test_remocao_apaga_conteudo_e_mantem_registro(session_factory):
    feed(session_factory, "messages_revoke_familia", "messages_revoke_familia_2")
    with session_factory() as s:
        m = msg(s, "fam3")
        assert m is not None and m.deleted_at is not None
        assert m.text is None and m.original_text is None


def test_echo_edicao_e_remocao(session_factory):
    feed(
        session_factory,
        "echo_text_trabalhista",
        "echo_edit_trabalhista",
        "echo_text_trabalhista_2",
        "echo_revoke_trabalhista",
    )
    with session_factory() as s:
        assert "holerites" in msg(s, "tra2").text
        assert msg(s, "tra3").deleted_at is not None


def test_edicao_antes_da_original_tenta_de_novo(session_factory):
    t0 = datetime.now(UTC)
    report = feed(session_factory, "messages_edit_familia", now=t0)
    assert report.retried == 1
    with session_factory() as s:
        ev = s.scalar(select(RawEvent))
        assert not ev.processed and ev.attempts == 1
        assert ev.last_error_type == "OriginalNotYetReceivedError"
        assert ev.next_attempt_at > t0

    # A original chega; depois do recuo, a edição é aplicada.
    feed(session_factory, "messages_text_familia", now=t0)
    process_pending(session_factory, now=t0 + timedelta(hours=1))
    with session_factory() as s:
        assert "R$ 5.000" in msg(s, "fam1").text
        assert all(e.processed for e in s.scalars(select(RawEvent)))


def test_edicao_orfa_desiste_apos_tentativas(session_factory):
    t = datetime.now(UTC)
    feed(session_factory, "messages_edit_familia", now=t)
    for _ in range(MAX_ATTEMPTS):
        t += timedelta(days=1)
        process_pending(session_factory, now=t)
    with session_factory() as s:
        ev = s.scalar(select(RawEvent))
        assert ev.processed  # última tentativa ignora a edição sem original
        alert = s.scalar(select(SystemAlert).where(SystemAlert.kind == "technical"))
        assert alert.code.startswith("orphan_edit:")


def test_payload_corrompido_falha_com_alerta(session_factory):
    with session_factory() as s:
        store_raw_event(s, b'{"entry": [{"changes": "nao-e-lista"}]}', "meta_direct")
    t = datetime.now(UTC)
    for _ in range(MAX_ATTEMPTS):
        process_pending(session_factory, now=t)
        t += timedelta(days=1)
    with session_factory() as s:
        ev = s.scalar(select(RawEvent))
        assert not ev.processed and ev.attempts == MAX_ATTEMPTS
        assert ev.last_error_type  # só o nome da exceção
        assert s.scalar(select(SystemAlert).where(SystemAlert.code.like("raw_event_failed:%")))
    # Esgotado: não volta para a fila.
    assert process_pending(session_factory, now=t + timedelta(days=30)).processed == 0


# ---------------------------------------------------------------- histórico


def test_historico_em_fases_e_lotes(session_factory):
    feed(
        session_factory,
        "history_phase0_chunk1",
        "history_phase0_chunk2",
        "history_phase1_chunk1",
        "history_phase2_chunk1",
    )
    with session_factory() as s:
        chunks = s.scalars(select(HistorySyncChunk).order_by("phase", "chunk_order")).all()
        assert [(c.phase, c.chunk_order, c.progress) for c in chunks] == [
            (0, 1, 20),
            (0, 2, 40),
            (1, 1, 70),
            (2, 1, 100),
        ]
        # h-fam1 veio na fase 0 e de novo na fase 2: uma só mensagem.
        assert count(s, Message) == 5
        out = msg(s, "h-fam2")
        assert out.direction == MessageDirection.OUT and out.origin == MessageOrigin.HISTORY
        placeholders = s.scalars(select(Media).where(Media.status == MediaStatus.UNAVAILABLE))
        assert len(placeholders.all()) == 2


def test_lote_de_historico_repetido_nao_duplica(session_factory):
    payload = dumps(scenarios()["history_phase0_chunk1"])
    with session_factory() as s:
        store_raw_event(s, payload, "meta_direct")
        # Mesmo lote com bytes diferentes (ex.: reenvio com espaço): passa pelo hash,
        # mas é barrado pelo wamid e pela chave (phase, chunk_order).
        store_raw_event(s, payload + b" ", "meta_direct")
    process_pending(session_factory)
    with session_factory() as s:
        assert count(s, Message) == 2 and count(s, HistorySyncChunk) == 1


def test_midia_do_historico_completa_placeholder(session_factory):
    feed(session_factory, "history_phase1_chunk1", "history_media_trabalhista")
    with session_factory() as s:
        m = msg(s, "h-tra2")
        assert m.type == "image" and m.text == "Holerite de outubro (fictício)"
        [media] = m.media
        assert media.status == MediaStatus.PENDING
        assert media.wa_media_id == "MEDIA_FICTICIA_IMG_HIST_TRA"
        # A mídia antiga continua indisponível (etapa 04).
        [old] = msg(s, "h-tra1").media
        assert old.status == MediaStatus.UNAVAILABLE and old.wa_media_id is None


def test_midia_do_historico_sem_placeholder_cria_mensagem(session_factory):
    feed(session_factory, "history_media_trabalhista")
    with session_factory() as s:
        m = msg(s, "h-tra2")
        assert m.origin == MessageOrigin.HISTORY and m.media[0].status == MediaStatus.PENDING


def test_historico_recusado_alerta_unico(session_factory):
    feed(session_factory, "history_declined")
    sc = dict(scenarios()["history_declined"])
    with session_factory() as s:
        store_raw_event(s, dumps(sc) + b"\n", "meta_direct")  # reenvio com bytes diferentes
    process_pending(session_factory)
    with session_factory() as s:
        alerts = s.scalars(select(SystemAlert).where(SystemAlert.code == "2593109")).all()
        assert len(alerts) == 1 and alerts[0].kind == "history_declined"
        assert alerts[0].resolved_at is None


# ---------------------------------------------------------------- agenda e exclusões


def test_agenda_add_edit_remove(session_factory):
    feed(session_factory, "state_sync_add", "state_sync_edit", "state_sync_remove")
    with session_factory() as s:
        assert contact(s, CLIENTE_FAM).saved_name == "Fulana de Teste (revisional)"
        prima = contact(s, PESSOAL)
        assert prima.saved_name is None and prima.saved_name_removed_at is not None


def test_contato_excluido_nao_recebe_mensagens(session_factory):
    feed(session_factory, "messages_text_familia")
    with session_factory() as s:
        contact(s, CLIENTE_FAM).excluded = True
        s.commit()
    feed(session_factory, "messages_audio_familia", "state_sync_edit")
    with session_factory() as s:
        assert count(s, Message) == 1 and count(s, Media) == 0
        assert contact(s, CLIENTE_FAM).saved_name is None
        assert all(e.processed for e in s.scalars(select(RawEvent)))


def test_contato_pessoal_nao_recebe_mensagens(session_factory):
    feed(session_factory, "messages_text_familia")
    with session_factory() as s:
        contact(s, CLIENTE_FAM).classification = ContactClassification.PERSONAL
        s.commit()
    feed(session_factory, "messages_audio_familia")
    with session_factory() as s:
        assert count(s, Message) == 1


def test_grupo_e_status_nao_gravam_nada(session_factory):
    report = feed(session_factory, "group_message", "statuses_only")
    assert report.processed == 2
    with session_factory() as s:
        assert count(s, Message) == 0 and count(s, Contact) == 0


def test_fluxo_completo_do_simulador(session_factory):
    report = feed(session_factory, *scenarios())
    assert report.failed == 0
    process_pending(session_factory, now=datetime.now(UTC) + timedelta(hours=2))
    with session_factory() as s:
        assert all(e.processed for e in s.scalars(select(RawEvent)))
        assert count(s, Contact) == 4  # 3 clientes + 1 contato pessoal da agenda
        assert s.scalar(select(SystemAlert).where(SystemAlert.code == "2593109"))
