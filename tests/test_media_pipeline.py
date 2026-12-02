"""Download, liberação por classificação, processamento e retenção (PostgreSQL).

Somente dados FICTÍCIOS; provedor do WhatsApp e APIs de IA simulados.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.domain.models import (
    ContactClassification,
    Media,
    MediaStatus,
    Message,
    SystemAlert,
    UsageLog,
)
from app.services.llm.client import LLMConfigError, LLMRefusalError
from app.services.media import processor
from app.services.media.download import DOWNLOAD_MAX_ATTEMPTS, download_pending
from app.services.media.gating import (
    purge_for_contact,
    release_for_contact,
    sync_media_with_classification,
)
from app.services.media.processor import media_kind, process_ready
from app.services.media.retention import purge_raw_media
from app.services.media.text import AUDIO_LABEL, message_searchable_text
from app.services.transcription.audio import TranscriptionError, TranscriptionResult
from app.services.whatsapp.provider import MediaDownloadError
from tests.media_helpers import (
    FakeProvider,
    all_media,
    feed,
    make_client,
    set_classification,
)

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
TRES_MIDIAS = (
    "messages_audio_familia",
    "messages_document_sucessoes",
    "messages_image_trabalhista",
)


def baixar(session_factory, provider=None, now=NOW):
    return download_pending(session_factory, provider=provider or FakeProvider(), now=now)


def by_mime(medias, prefix):
    return next(m for m in medias if (m.mime_type or "").startswith(prefix))


@pytest.fixture
def fake_readers(monkeypatch):
    """Substitui as chamadas de IA do processador por respostas fictícias."""
    calls = []

    def fake_transcribe(data, mime, *, media_id=None, session_factory=None):
        calls.append(("audio", media_id))
        return TranscriptionResult(text="Áudio fictício: a renda do pai é R$ 4.000.",
                                   duration_seconds=12.5, segments=1)  # fmt: skip

    def fake_pdf(data, *, media_id=None, session_factory=None):
        calls.append(("pdf", media_id))
        return type("R", (), {"text": "CERTIDÃO FICTÍCIA"})()

    def fake_image(data, *, media_id=None, session_factory=None):
        calls.append(("image", media_id))
        return type("R", (), {"description": "RG (frente)", "text": "NOME FICTÍCIO"})()

    monkeypatch.setattr(processor, "transcribe", fake_transcribe)
    monkeypatch.setattr(processor, "read_pdf", fake_pdf)
    monkeypatch.setattr(processor, "read_image", fake_image)
    return calls


# ---------------------------------------------------------------- download


def test_download_de_contato_nao_classificado_fica_aguardando(session_factory, media_dir):
    feed(session_factory, *TRES_MIDIAS)
    provider = FakeProvider()
    report = baixar(session_factory, provider)
    assert report.awaiting == 3 and report.downloaded == 0
    for m in all_media(session_factory):
        assert m.status == MediaStatus.AWAITING_CLASSIFICATION
        assert m.storage_path and (media_dir / m.storage_path).exists()
        assert m.file_size > 0 and len(m.file_sha256) == 64 and m.downloaded_at == NOW
        bruto = (media_dir / m.storage_path).read_bytes()
        assert b"conteudo ficticio" not in bruto  # cifrado
    assert len(provider.calls) == 3


def test_download_de_cliente_entra_na_fila(session_factory, media_dir):
    feed(session_factory, "messages_audio_familia")
    make_client(session_factory)
    report = baixar(session_factory)
    assert report.downloaded == 1
    assert all_media(session_factory)[0].status == MediaStatus.DOWNLOADED


def test_contato_pessoal_nao_baixa(session_factory, media_dir):
    feed(session_factory, "messages_audio_familia")
    set_classification(session_factory, ContactClassification.PERSONAL)
    provider = FakeProvider()
    report = baixar(session_factory, provider)
    assert report.purged == 1 and provider.calls == []
    m = all_media(session_factory)[0]
    assert m.status == MediaStatus.PURGED and m.storage_path is None


def test_figurinha_nao_e_baixada(session_factory, media_dir):
    feed(session_factory, "messages_audio_familia")
    with session_factory() as s:
        s.scalar(select(Message)).type = "sticker"
        s.commit()
    provider = FakeProvider()
    assert baixar(session_factory, provider).skipped == 1 and provider.calls == []


def test_falha_no_download_tenta_de_novo_e_depois_alerta(session_factory, media_dir):
    feed(session_factory, "messages_audio_familia")
    provider = FakeProvider(exc=MediaDownloadError("falha fictícia"))
    report = baixar(session_factory, provider)
    assert report.retried == 1
    m = all_media(session_factory)[0]
    assert m.status == MediaStatus.PENDING and m.attempts == 1
    assert m.next_attempt_at == NOW + timedelta(minutes=2)
    assert m.last_error_type == "MediaDownloadError"
    # antes do recuo, nada acontece
    assert baixar(session_factory, provider, NOW + timedelta(minutes=1)).retried == 0

    later = NOW
    for _ in range(DOWNLOAD_MAX_ATTEMPTS - 1):
        later += timedelta(days=1)
        baixar(session_factory, provider, later)
    m = all_media(session_factory)[0]
    assert m.status == MediaStatus.FAILED and m.attempts == DOWNLOAD_MAX_ATTEMPTS
    with session_factory() as s:
        alert = s.scalar(select(SystemAlert))
        assert alert.code == f"media_download_failed:{m.id}"
    assert list(media_dir.rglob("*.bin")) == []


# ---------------------------------------------------------------- classificação


def test_contato_vira_cliente_e_midia_entra_na_fila(session_factory, media_dir):
    feed(session_factory, *TRES_MIDIAS)
    baixar(session_factory)
    assert sync_media_with_classification(session_factory, NOW).released == 0
    make_client(session_factory)
    report = sync_media_with_classification(session_factory, NOW)
    assert report.released == 3
    assert {m.status for m in all_media(session_factory)} == {MediaStatus.DOWNLOADED}


def test_lead_tambem_e_processavel(session_factory, media_dir):
    feed(session_factory, "messages_audio_familia")
    baixar(session_factory)
    set_classification(session_factory, ContactClassification.LEAD)
    with session_factory() as s:
        contact_id = s.scalar(select(Message.contact_id))
    assert release_for_contact(session_factory, contact_id) == 1


def test_contato_pessoal_ou_excluido_apaga_midia(session_factory, media_dir, fake_readers):
    feed(session_factory, *TRES_MIDIAS)
    make_client(session_factory)
    baixar(session_factory)
    process_ready(session_factory, now=NOW)
    assert list(media_dir.rglob("*.bin"))
    set_classification(session_factory, excluded=True)
    report = sync_media_with_classification(session_factory, NOW)
    assert report.purged == 3
    for m in all_media(session_factory):
        assert m.status == MediaStatus.PURGED and m.purged_at == NOW
        assert m.storage_path is None and m.extracted_text is None
        assert m.doc_description is None and m.caption is None
    assert list(media_dir.rglob("*.bin")) == []


def test_purge_for_contact_so_age_em_contato_bloqueado(session_factory, media_dir):
    feed(session_factory, "messages_audio_familia")
    baixar(session_factory)
    with session_factory() as s:
        contact_id = s.scalar(select(Message.contact_id))
    assert purge_for_contact(session_factory, contact_id, NOW) == 0  # ainda unknown
    set_classification(session_factory, ContactClassification.PERSONAL)
    assert purge_for_contact(session_factory, contact_id, NOW) == 1


# ---------------------------------------------------------------- processamento


def test_processa_audio_pdf_e_imagem(session_factory, media_dir, fake_readers):
    feed(session_factory, *TRES_MIDIAS)
    make_client(session_factory)
    baixar(session_factory)
    report = process_ready(session_factory, now=NOW)
    assert report.processed == 3
    medias = all_media(session_factory)
    audio_m = by_mime(medias, "audio/")
    assert audio_m.extracted_text.startswith("Áudio fictício") and audio_m.duration_seconds == 12.5
    assert by_mime(medias, "application/pdf").extracted_text == "CERTIDÃO FICTÍCIA"
    img = by_mime(medias, "image/")
    assert img.doc_description == "RG (frente)" and img.extracted_text == "NOME FICTÍCIO"
    for m in medias:
        assert m.status == MediaStatus.PROCESSED and m.processed_at == NOW
        assert m.storage_path  # o bruto fica até a retenção


def test_nao_processa_contato_nao_classificado(session_factory, media_dir, fake_readers):
    feed(session_factory, "messages_audio_familia")
    baixar(session_factory)
    assert process_ready(session_factory, now=NOW).processed == 0
    assert fake_readers == []


def test_contato_que_deixou_de_ser_cliente_volta_a_aguardar(
    session_factory, media_dir, fake_readers
):
    feed(session_factory, "messages_audio_familia")
    make_client(session_factory)
    baixar(session_factory)
    set_classification(session_factory, ContactClassification.UNKNOWN)
    report = process_ready(session_factory, now=NOW)
    assert report.returned == 1 and fake_readers == []
    assert all_media(session_factory)[0].status == MediaStatus.AWAITING_CLASSIFICATION


def test_falha_tres_vezes_e_marca_erro(session_factory, media_dir, monkeypatch):
    def quebra(*a, **k):
        raise TranscriptionError("falha fictícia")

    monkeypatch.setattr(processor, "transcribe", quebra)
    feed(session_factory, "messages_audio_familia")
    make_client(session_factory)
    baixar(session_factory)
    assert process_ready(session_factory, now=NOW).retried == 1
    m = all_media(session_factory)[0]
    assert m.attempts == 1 and m.next_attempt_at == NOW + timedelta(minutes=2)
    assert process_ready(session_factory, now=NOW + timedelta(minutes=3)).retried == 1
    assert process_ready(session_factory, now=NOW + timedelta(minutes=10)).failed == 1
    m = all_media(session_factory)[0]
    assert m.status == MediaStatus.FAILED and m.attempts == 3
    assert m.processed_at == NOW + timedelta(minutes=10)
    assert m.last_error_type == "TranscriptionError"
    with session_factory() as s:
        assert s.scalar(select(SystemAlert.code)) == f"media_processing_failed:{m.id}"


def test_recusa_do_modelo_falha_sem_nova_tentativa(session_factory, media_dir, monkeypatch):
    def recusa(*a, **k):
        raise LLMRefusalError("recusa")

    monkeypatch.setattr(processor, "read_image", recusa)
    feed(session_factory, "messages_image_trabalhista")
    make_client(session_factory)
    baixar(session_factory)
    assert process_ready(session_factory, now=NOW).failed == 1


def test_sem_chave_suspende_sem_gastar_tentativa(session_factory, media_dir, monkeypatch):
    def sem_chave(*a, **k):
        raise LLMConfigError("sem chave")

    monkeypatch.setattr(processor, "read_pdf", sem_chave)
    feed(session_factory, "messages_document_sucessoes")
    make_client(session_factory)
    baixar(session_factory)
    report = process_ready(session_factory, now=NOW)
    assert report.suspended is True
    m = all_media(session_factory)[0]
    assert m.status == MediaStatus.DOWNLOADED and m.attempts == 0


def test_documento_sem_leitor_fica_ignorado(session_factory, media_dir, fake_readers):
    feed(session_factory, "messages_document_sucessoes")
    with session_factory() as s:
        s.scalar(select(Media)).mime_type = "application/vnd.ms-excel"
        s.commit()
    make_client(session_factory)
    baixar(session_factory)
    assert process_ready(session_factory, now=NOW).skipped == 1
    assert all_media(session_factory)[0].status == MediaStatus.SKIPPED


def test_usage_log_gravado_sem_conteudo(session_factory, media_dir, monkeypatch):
    """Caminho real até o cliente de visão, com a API Anthropic simulada."""
    import json

    from app.services.media import documents
    from tests.media_helpers import FakeAnthropic, fake_image

    api = FakeAnthropic(text=json.dumps({"tipo_documento": "CNH", "texto": "FICTICIO"}))
    real = documents.read_image
    monkeypatch.setattr(processor, "read_image", lambda data, **kw: real(data, client=api, **kw))
    feed(session_factory, "messages_image_trabalhista")
    make_client(session_factory)
    with session_factory() as s:
        wa_media_id = s.scalar(select(Media.wa_media_id))
    baixar(session_factory, FakeProvider({wa_media_id: fake_image()}))
    assert process_ready(session_factory, now=NOW).processed == 1
    with session_factory() as s:
        log = s.scalar(select(UsageLog))
        m = s.scalar(select(Media))
        assert log.service == "image_vision" and log.provider == "anthropic"
        assert log.model == "claude-haiku-5-5" and log.media_id == m.id
        assert log.input_tokens == 1200 and log.output_tokens == 80
        assert log.success is True and log.error_type is None and log.duration_ms >= 0
        assert s.scalar(select(func.count()).select_from(UsageLog)) == 1


# ---------------------------------------------------------------- retenção


def test_retencao_conta_a_partir_do_processamento(
    session_factory, media_dir, fake_readers, monkeypatch
):
    monkeypatch.setenv("RETENTION_RAW_MEDIA_DAYS", "30")
    feed(session_factory, "messages_audio_familia", "messages_image_trabalhista")
    baixar(session_factory, now=NOW - timedelta(days=90))  # aguardando há 90 dias
    with session_factory() as s:
        audio_m = s.scalar(select(Media).where(Media.mime_type.like("audio/%")))
        audio_m.message.contact.classification = ContactClassification.CLIENT
        s.commit()
    sync_media_with_classification(session_factory, NOW)
    process_ready(session_factory, now=NOW)

    assert purge_raw_media(session_factory, NOW + timedelta(days=29)) == 0
    assert purge_raw_media(session_factory, NOW + timedelta(days=30)) == 1
    medias = all_media(session_factory)
    audio_m = by_mime(medias, "audio/")
    assert audio_m.status == MediaStatus.PURGED and audio_m.storage_path is None
    assert audio_m.extracted_text  # a transcrição fica
    # a mídia que aguarda classificação nunca é apagada pela retenção
    img = by_mime(medias, "image/")
    assert img.status == MediaStatus.AWAITING_CLASSIFICATION and img.storage_path
    assert (media_dir / img.storage_path).exists()
    assert len(list(media_dir.rglob("*.bin"))) == 1


def test_retencao_zero_apaga_logo_apos_processar(
    session_factory, media_dir, fake_readers, monkeypatch
):
    monkeypatch.setenv("RETENTION_RAW_MEDIA_DAYS", "0")
    feed(session_factory, "messages_audio_familia")
    make_client(session_factory)
    baixar(session_factory)
    assert purge_raw_media(session_factory, NOW) == 0  # ainda não processada
    process_ready(session_factory, now=NOW)
    assert purge_raw_media(session_factory, NOW) == 1
    assert list(media_dir.rglob("*.bin")) == []


# ---------------------------------------------------------------- texto pesquisável


def test_texto_pesquisavel_junta_mensagem_e_transcricao(session_factory, media_dir, fake_readers):
    feed(session_factory, "messages_audio_familia")
    make_client(session_factory)
    baixar(session_factory)
    with session_factory() as s:
        assert message_searchable_text(s.scalar(select(Message))) == ""  # ainda sem texto
    process_ready(session_factory, now=NOW)
    with session_factory() as s:
        msg = s.scalar(select(Message))
        text = message_searchable_text(msg)
        assert text.startswith(AUDIO_LABEL) and "renda do pai" in text
        assert msg.sent_at is not None  # data e hora da origem


def test_media_kind():
    m = Media(mime_type="audio/ogg; codecs=opus")
    assert media_kind(m, "audio") == "audio"
    assert media_kind(Media(mime_type="video/mp4"), "video") is None
    assert media_kind(Media(mime_type="application/pdf"), "document") == "pdf"
    assert media_kind(Media(mime_type="image/png"), "document") == "image"
    assert media_kind(Media(mime_type="application/msword"), "document") is None


def test_mensagem_apagada_apaga_a_midia(session_factory, media_dir, fake_readers):
    feed(session_factory, "messages_audio_familia")
    make_client(session_factory)
    baixar(session_factory)
    with session_factory() as s:
        s.scalar(select(Message)).deleted_at = NOW
        s.commit()
    assert sync_media_with_classification(session_factory, NOW).purged == 1
    assert process_ready(session_factory, now=NOW).processed == 0
    assert fake_readers == [] and list(media_dir.rglob("*.bin")) == []


def test_midia_de_mensagem_apagada_nao_e_baixada(session_factory, media_dir):
    feed(session_factory, "messages_audio_familia")
    with session_factory() as s:
        s.scalar(select(Message)).deleted_at = NOW
        s.commit()
    provider = FakeProvider()
    assert baixar(session_factory, provider).purged == 1 and provider.calls == []


def test_video_so_e_guardado(session_factory, media_dir, fake_readers):
    feed(session_factory, "messages_audio_familia")
    with session_factory() as s:
        s.scalar(select(Message)).type = "video"
        s.scalar(select(Media)).mime_type = "video/mp4"
        s.commit()
    make_client(session_factory)
    baixar(session_factory)
    assert process_ready(session_factory, now=NOW).skipped == 1
    m = all_media(session_factory)[0]
    assert m.status == MediaStatus.SKIPPED and m.extracted_text is None
    assert (media_dir / m.storage_path).exists() and fake_readers == []
