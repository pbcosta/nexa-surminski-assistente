"""Reexportação: alias, só o novo, cadeia pós-importação, Desfazer e cobertura.

Dados FICTÍCIOS.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.domain.models import (
    AuditLog,
    ChatAlias,
    ChatImport,
    ChatImportStatus,
    Contact,
    ContactClassification,
    Media,
    MediaStatus,
    Message,
)
from app.services import pipeline
from app.services.chat_import import service
from app.services.chat_import.errors import ImportRefusedError
from app.services.chat_import.undo import undo_import
from app.services.classification.purge import purge_due_contacts
from app.services.media import processor
from app.services.transcription.audio import TranscriptionResult
from tests.export_helpers import (
    ANA,
    AUDIO,
    DRA,
    WA,
    add_contact,
    android_named_zip,
    android_text,
    ios_named_zip,
    lines,
    stage,
)

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("media_dir")]
CLS = ContactClassification
OUTRO = "5551922220000"


def create(sf, data: bytes) -> ChatImport:
    with sf() as s:
        return service.create_import(s, stage(data))


def confirm(sf, item: ChatImport, cid: int, author: str = ANA) -> None:
    with sf() as s:
        authors = service._authors(s.get(ChatImport, item.id))
        service.confirm(s, item.id, cid, authors.index(author))


def get(sf, model, pk):
    with sf() as s:
        return s.get(model, pk)


def first_import(sf, cid: int, data: bytes) -> ChatImport:
    item = create(sf, data)
    assert item.status == ChatImportStatus.AWAITING_CONFIRMATION
    confirm(sf, item, cid)
    service.process_imports(sf)
    return get(sf, ChatImport, item.id)


def run(sf, data: bytes) -> ChatImport:
    item = create(sf, data)
    service.process_imports(sf)
    return get(sf, ChatImport, item.id)


def count(sf, model) -> int:
    with sf() as s:
        return s.scalar(select(func.count()).select_from(model))


@pytest.fixture
def ana(session_factory) -> int:
    return add_contact(session_factory, saved_name=ANA)


@pytest.fixture
def transcriptions(monkeypatch) -> list:
    calls = []

    def fake(*a, **k):
        calls.append(1)
        return TranscriptionResult("fala fictícia", 2.0, 1)

    monkeypatch.setattr(processor, "transcribe", fake)
    return calls


# ---------------------------------------------------------------- alias


def test_segunda_importacao_associa_sozinha(session_factory, ana):
    first = first_import(session_factory, ana, android_named_zip(lines(10)))
    assert first.status == ChatImportStatus.DONE and first.associated_by == "lawyer"
    with session_factory() as s:
        kinds = sorted(a.kind for a in s.scalars(select(ChatAlias)))
        assert kinds == ["author", "title"]
        assert s.scalar(select(ChatAlias.confirmed_by)) == "advogada"
    second = create(session_factory, android_named_zip(lines(12)))
    assert second.status == ChatImportStatus.QUEUED
    assert second.associated_by == "alias" and second.contact_id == ana


def test_alias_de_ios_pelo_autor(session_factory, ana):
    first_import(session_factory, ana, ios_named_zip(lines(10)))
    second = create(session_factory, ios_named_zip(lines(12)))
    assert second.associated_by == "alias" and second.contact_id == ana


def test_mesmo_titulo_sem_mensagem_em_comum_nao_associa(session_factory, ana):
    first_import(session_factory, ana, android_named_zip(lines(10)))
    other = android_named_zip(lines(6, start=500))  # outra pessoa, mesmo nome salvo
    assert create(session_factory, other).status == ChatImportStatus.AWAITING_CONFIRMATION


def test_titulo_igual_de_dois_contatos_nao_associa(session_factory, ana):
    first_import(session_factory, ana, android_named_zip(lines(10)))
    homonimo = add_contact(session_factory, wa=OUTRO, saved_name=ANA)
    first_import(session_factory, homonimo, android_named_zip(lines(6, start=500)))
    again = create(session_factory, android_named_zip(lines(12)))
    assert again.status == ChatImportStatus.AWAITING_CONFIRMATION


def test_nome_mudou_no_celular_pede_confirmacao(session_factory, ana):
    first_import(session_factory, ana, android_named_zip(lines(10)))
    renamed = [(m, "Ana E. Cliente" if who == ANA else who, t) for m, who, t in lines(12)]
    item = create(session_factory, android_named_zip(renamed, name="Ana E. Cliente"))
    assert item.status == ChatImportStatus.AWAITING_CONFIRMATION


def test_alias_de_contato_bloqueado_recusa(session_factory, ana):
    first_import(session_factory, ana, android_named_zip(lines(10)))
    with session_factory() as s:
        s.get(Contact, ana).excluded = True
        s.commit()
    with pytest.raises(ImportRefusedError):
        create(session_factory, android_named_zip(lines(12)))


def test_expurgo_apaga_o_alias(session_factory, ana):
    first_import(session_factory, ana, android_named_zip(lines(10)))
    with session_factory() as s:
        c = s.get(Contact, ana)
        c.excluded = True
        s.commit()
    assert purge_due_contacts(session_factory) == 1
    assert count(session_factory, ChatAlias) == 0
    c = get(session_factory, Contact, ana)
    assert c.covered_until is None and c.last_import_at is None


# ---------------------------------------------------------------- reexportação incremental


def test_100_mais_20_grava_so_20_e_nao_reprocessa(
    session_factory, ana, transcriptions, monkeypatch
):
    audio_line = (1, ANA, "\u200ePTT-20260310-WA0001.opus (arquivo anexado)")
    base = [audio_line, *lines(99, start=1)]
    files = {"PTT-20260310-WA0001.opus": AUDIO}
    first = first_import(session_factory, ana, android_named_zip(base, files=files))
    assert first.n_new == 100
    pipeline.run_requested(session_factory)
    assert len(transcriptions) == 1
    with session_factory() as s:
        assert s.scalar(select(Media.status)) == MediaStatus.PROCESSED

    from app.services.classification import service as classification

    monkeypatch.setattr(classification, "classify", lambda *a, **k: pytest.fail("IA chamada"))
    second = run(session_factory, android_named_zip(base + lines(20, start=100), files=files))
    assert second.associated_by == "alias"
    assert (second.n_new, second.n_duplicate) == (20, 100)
    pipeline.run_requested(session_factory)
    assert len(transcriptions) == 1  # áudio antigo não foi transcrito de novo
    assert count(session_factory, Message) == 120
    previous = service.local_time(first.last_at)
    assert service.summary_pt(second) == f"20 mensagens novas desde {previous}"


def test_android_depois_iphone_mesma_conversa(session_factory, ana):
    first_import(session_factory, ana, android_named_zip(lines(30)))
    item = create(session_factory, ios_named_zip(lines(30)))
    assert item.associated_by == "alias"
    service.process_imports(session_factory)
    done = get(session_factory, ChatImport, item.id)
    assert (done.n_new, done.n_duplicate) == (0, 30)
    assert count(session_factory, Message) == 30


def test_sem_midia_depois_com_midia_preenche(session_factory, ana, transcriptions):
    msgs = [(1, ANA, "‎PTT-20260310-WA0001.opus (arquivo anexado)"), *lines(9, start=1)]
    first_import(session_factory, ana, android_named_zip(msgs))  # zip sem o arquivo
    with session_factory() as s:
        assert s.scalar(select(Media.status)) == MediaStatus.UNAVAILABLE
    second = run(
        session_factory, android_named_zip(msgs, files={"PTT-20260310-WA0001.opus": AUDIO})
    )
    assert (second.n_new, second.n_media) == (0, 1)
    pipeline.run_requested(session_factory)
    with session_factory() as s:
        assert s.scalar(select(Media.status)) == MediaStatus.PROCESSED
    assert len(transcriptions) == 1


# ---------------------------------------------------------------- cobertura e cadeia


def test_cobertura_do_contato(session_factory, ana):
    first = first_import(session_factory, ana, android_named_zip(lines(10)))
    c = get(session_factory, Contact, ana)
    assert c.covered_until == first.last_at and c.last_import_at == first.finished_at
    assert first.previous_covered_until is None
    assert service.summary_pt(first) == "10 mensagens novas"
    # Export mais antigo não faz a cobertura voltar.
    run(session_factory, android_named_zip(lines(4)))
    assert get(session_factory, Contact, ana).covered_until == first.last_at


def test_cadeia_marca_processado(session_factory, ana, transcriptions, monkeypatch):
    from app.services.case_files import service as case_files
    from app.services.registration import service as registration

    monkeypatch.setattr(registration, "extract", lambda *a, **k: [])  # cadastro (etapa 06)
    monkeypatch.setattr(case_files, "pipeline_step", lambda *a, **k: None)  # etapa 07
    msgs = [(1, ANA, "‎PTT-20260310-WA0001.opus (arquivo anexado)"), *lines(5, start=1)]
    item = first_import(
        session_factory, ana, android_named_zip(msgs, files={"PTT-20260310-WA0001.opus": AUDIO})
    )
    assert get(session_factory, Contact, ana).pipeline_requested_at is not None
    report = pipeline.run_requested(session_factory)
    assert report.contacts == 1 and report.failed == 0
    assert get(session_factory, ChatImport, item.id).processed_at is not None
    assert get(session_factory, Contact, ana).pipeline_requested_at is None
    assert len(transcriptions) == 1


def test_cadeia_classifica_contato_novo_sem_esperar(session_factory, monkeypatch):
    cid = add_contact(session_factory, saved_name=ANA, classification=CLS.UNKNOWN)
    called = []
    from app.services.classification import service as classification

    monkeypatch.setattr(classification, "classify_one", lambda f, c, n: called.append(c))
    first_import(session_factory, cid, android_named_zip(lines(10)))
    pipeline.run_requested(session_factory)
    assert called == [cid]


def test_cadeia_sem_mensagens_suficientes_espera_a_varredura(session_factory, monkeypatch):
    cid = add_contact(session_factory, saved_name=ANA, classification=CLS.UNKNOWN)
    from app.services.classification import service as classification

    monkeypatch.setattr(
        classification, "classify_one", lambda *a: pytest.fail("classificou cedo demais")
    )
    first_import(session_factory, cid, android_named_zip(lines(2)))
    pipeline.run_requested(session_factory)


def test_cadeia_nao_le_midia_de_contato_sem_classe(session_factory, monkeypatch, transcriptions):
    cid = add_contact(session_factory, saved_name=ANA, classification=CLS.UNKNOWN)
    from app.services.classification import service as classification

    monkeypatch.setattr(classification, "classify_one", lambda *a: "stale")
    msgs = [(1, ANA, "‎PTT-20260310-WA0001.opus (arquivo anexado)"), *lines(5, start=1)]
    first_import(
        session_factory, cid, android_named_zip(msgs, files={"PTT-20260310-WA0001.opus": AUDIO})
    )
    pipeline.run_requested(session_factory)
    assert transcriptions == []
    with session_factory() as s:
        assert s.scalar(select(Media.status)) == MediaStatus.AWAITING_CLASSIFICATION


def test_passos_futuros_ignorados_e_falha_nao_para(session_factory, ana, monkeypatch, caplog):
    seen = []
    monkeypatch.setattr(
        pipeline,
        "POST_IMPORT_STEPS",
        [
            ("quebra", lambda f, c, n: (_ for _ in ()).throw(RuntimeError("x"))),
            ("futuro", None),
            ("registra", lambda f, c, n: seen.append(c)),
        ],
    )
    first_import(session_factory, ana, android_named_zip(lines(4)))
    caplog.set_level(logging.ERROR)
    report = pipeline.run_requested(session_factory)
    assert seen == [ana] and report.failed == 1
    assert "cadeia: passo falhou" in caplog.text


def test_pedido_durante_a_cadeia_nao_se_perde(session_factory, ana, monkeypatch):
    first_import(session_factory, ana, android_named_zip(lines(4)))

    def again(f, c, n):
        with f() as s:
            pipeline.request(s, c, datetime.now(UTC) + timedelta(seconds=1))
            s.commit()

    monkeypatch.setattr(pipeline, "POST_IMPORT_STEPS", [("pede", again)])
    pipeline.run_requested(session_factory)
    assert get(session_factory, Contact, ana).pipeline_requested_at is not None


# ---------------------------------------------------------------- desfazer


def test_desfazer_remove_so_o_que_a_importacao_criou(session_factory, ana, media_dir):
    first = first_import(session_factory, ana, android_named_zip(lines(10)))
    msgs = [*lines(12), (40, ANA, "‎PTT-20260310-WA0001.opus (arquivo anexado)")]
    second = run(
        session_factory, android_named_zip(msgs, files={"PTT-20260310-WA0001.opus": AUDIO})
    )
    assert second.n_new == 3
    with session_factory() as s:
        path = s.scalar(select(Media.storage_path))
    assert (media_dir / path).exists()
    with session_factory() as s:
        assert undo_import(s, second.id, "advogada") == 3
    assert count(session_factory, Message) == 10 and count(session_factory, Media) == 0
    assert not (media_dir / path).exists()
    undone = get(session_factory, ChatImport, second.id)
    assert undone.status == ChatImportStatus.UNDONE and undone.undone_at is not None
    c = get(session_factory, Contact, ana)
    assert c.covered_until == first.last_at and c.classification == CLS.CLIENT
    assert count(session_factory, ChatAlias) == 2  # alias fica (D45)
    with session_factory() as s:
        log = s.scalar(select(AuditLog).where(AuditLog.action == "import_undone"))
        assert log.contact_id == ana and log.actor == "advogada"
    with session_factory() as s, pytest.raises(ImportRefusedError):
        undo_import(s, second.id, "advogada")  # duas vezes, não


def test_desfazer_depois_do_prazo(session_factory, ana):
    item = first_import(session_factory, ana, android_named_zip(lines(4)))
    later = item.finished_at + timedelta(days=7, minutes=1)
    with session_factory() as s, pytest.raises(ImportRefusedError):
        undo_import(s, item.id, "advogada", now=later)


def test_desfazer_pela_tela(web, session_factory, ana):
    item = first_import(session_factory, ana, android_named_zip(lines(4)))
    page = web.get(f"/painel/importar/{item.id}").text
    assert "Desfazer esta importação" in page and f"CLI-{ana:04d}" in page
    assert "4 mensagens novas" in page and "Conversa lida até" in page
    assert web.post(f"/painel/importar/{item.id}/desfazer").json()["removidas"] == 4
    assert web.post(f"/painel/importar/{item.id}/desfazer").status_code == 422
    assert "Desfeita" in web.get("/painel/importar").text


def test_tela_mostra_associacao_pelo_alias(web, session_factory, ana):
    first_import(session_factory, ana, android_named_zip(lines(10)))
    iid = web.post("/painel/importar", content=android_named_zip(lines(12))).json()["id"]
    page = web.get(f"/painel/importar/{iid}").text
    assert f"Associada a CLI-{ana:04d} pela importação anterior" in page


# ---------------------------------------------------------------- conversas desatualizadas


def test_lista_de_conversas_desatualizadas(web, session_factory, ana):
    recente = add_contact(session_factory, wa=OUTRO, saved_name="Bruno Exemplo")
    pessoal = add_contact(session_factory, wa="5551933330000", classification=CLS.PERSONAL)
    lead_nunca = add_contact(
        session_factory, wa="5551944440000", saved_name="Caio Exemplo", classification=CLS.LEAD
    )
    now = datetime.now(UTC)
    with session_factory() as s:
        s.get(Contact, ana).last_import_at = now - timedelta(days=8)
        s.get(Contact, recente).last_import_at = now - timedelta(days=1)
        s.get(Contact, pessoal).last_import_at = now - timedelta(days=30)
        s.commit()
    page = web.get("/painel/desatualizadas").text
    assert f"CLI-{ana:04d}" in page and f"CLI-{lead_nunca:04d}" in page
    assert "nunca importada" in page
    assert f"CLI-{recente:04d}" not in page and f"CLI-{pessoal:04d}" not in page


# ---------------------------------------------------------------- logs


def test_logs_sem_titulo_arquivo_telefone_ou_conteudo(web, session_factory, ana, caplog):
    caplog.set_level(logging.DEBUG)
    first_import(session_factory, ana, android_named_zip(lines(10)))
    web.post("/painel/importar", content=android_named_zip(lines(12)))
    service.process_imports(session_factory)
    pipeline.run_requested(session_factory)
    joined = caplog.text + " ".join(str(vars(r)) for r in caplog.records)
    for secret in (ANA, DRA, WA, "ficticia numero", "Conversa do WhatsApp", ".txt"):
        assert secret not in joined
    assert android_text(lines(1)).split(" - ")[1].strip() not in joined
