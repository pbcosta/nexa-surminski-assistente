"""Cadastro de clientes (etapa 06). Somente dados FICTÍCIOS.

Os CPFs são calculados aqui a partir de bases de 9 dígitos inventadas: nenhum número
de CPF completo fica escrito no código. A IA é simulada por um "oráculo" que devolve
os valores combinados no teste, achando o `id` da mensagem que contém cada trecho.
"""

from __future__ import annotations

import html
import json
import logging
import re
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.domain.models import (
    AuditLog,
    ChatImport,
    ChatImportStatus,
    Client,
    ClientKind,
    Contact,
    ContactClassification,
    EvidenceStatus,
    FieldEvidence,
    MediaStatus,
    SystemAlert,
    UsageLog,
)
from app.services import pipeline
from app.services.chat_import import service as imports
from app.services.chat_import.undo import undo_import
from app.services.classification import purge
from app.services.llm import client as llm_client
from app.services.media import processor
from app.services.media.documents import ImageResult
from app.services.registration import review
from app.services.registration.extractor import Unit, parse, value_in_excerpt
from app.services.registration.service import extract_for_contact, extract_pending, has_signal
from app.services.registration.validation import (
    cpf_checksum_ok,
    cpf_status,
    format_phone,
    names_differ,
    normalize_email,
    normalize_name,
    normalize_postal_code,
    normalize_state,
)
from tests.export_helpers import (
    ANA,
    WA,
    add_contact,
    android_named_zip,
    ios_named_zip,
    stage,
)

CLS = ContactClassification


def cpf(base: str, valid: bool = True) -> str:
    """CPF fictício formatado, calculado a partir de uma base de 9 dígitos."""
    digits = base
    for size in (9, 10):
        total = sum(int(d) * w for d, w in zip(digits, range(size + 1, 1, -1), strict=True))
        digits += str((total * 10) % 11 % 10)
    if not valid:
        digits = digits[:9] + str((int(digits[9]) + 1) % 10) + digits[10]
    return f"{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:]}"


CPF_OK = cpf("390533447")
CPF_BAD = cpf("390533447", valid=False)
EMAIL = "ana.exemplo@example.com"


# ---------------------------------------------------------------- IA simulada


class Oracle:
    """Imita a API: para cada campo combinado, procura a mensagem com o trecho."""

    def __init__(self, facts: dict | None = None):
        self.facts: dict[str, tuple[str, str] | tuple[str, str, float]] = facts or {}
        self.calls: list[str] = []
        self.exc: Exception | None = None
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        text = kwargs["messages"][0]["content"][0]["text"]
        self.calls.append(text)
        if self.exc is not None:
            raise self.exc
        rows = re.findall(r'<m id="(\w+)"[^>]*>(.*?)</m>', text, re.S)
        out = {}
        for name in (
            "nome_completo", "cpf", "email", "logradouro_numero", "complemento",
            "bairro", "cidade", "uf", "cep",
        ):  # fmt: skip
            fact = self.facts.get(name)
            out[name] = None
            if fact is None:
                continue
            value, excerpt, *conf = fact
            for uid, body in rows:
                if excerpt in html.unescape(body):
                    out[name] = {
                        "valor": value,
                        "message_id": uid,
                        "trecho": excerpt,
                        "confianca": conf[0] if conf else 0.9,
                    }
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=json.dumps(out))],
            usage=SimpleNamespace(input_tokens=900, output_tokens=60),
        )


@pytest.fixture
def oracle(monkeypatch) -> Oracle:
    fake = Oracle()
    monkeypatch.setattr(llm_client, "_client", lambda: fake)
    return fake


pytestmark = pytest.mark.usefixtures("media_dir")


@pytest.fixture(autouse=True)
def _sem_ficha_do_caso(monkeypatch):
    """Estes testes contam só as chamadas do cadastro: a etapa 07 tem os seus."""
    from app.services.case_files import service as case_files

    monkeypatch.setattr(case_files, "pipeline_step", lambda *a, **k: None)


# ---------------------------------------------------------------- importação


@pytest.fixture
def ana(session_factory) -> int:
    return add_contact(session_factory, saved_name=ANA)


def msgs(*texts: str, start: int = 0, author: str = ANA) -> list[tuple]:
    """(minuto, autor, texto). Começa às 05:00 de 10/03/2026 em Brasília."""
    return [(start + i * 2, author, t) for i, t in enumerate(texts)]


def import_zip(sf, cid: int, data: bytes) -> ChatImport:
    with sf() as s:
        item = imports.create_import(s, stage(data))
    if item.status == ChatImportStatus.AWAITING_CONFIRMATION:
        with sf() as s:
            authors = imports._authors(s.get(ChatImport, item.id))
            imports.confirm(s, item.id, cid, authors.index(ANA))
    imports.process_imports(sf)
    pipeline.run_requested(sf)
    with sf() as s:
        return s.get(ChatImport, item.id)


def client_of(sf, cid: int) -> Client:
    with sf() as s:
        return s.scalar(select(Client).where(Client.contact_id == cid))


def evidences(sf, field: str | None = None) -> list[FieldEvidence]:
    with sf() as s:
        q = select(FieldEvidence).order_by(FieldEvidence.id)
        if field:
            q = q.where(FieldEvidence.field == field)
        return list(s.scalars(q).all())


def count(sf, model) -> int:
    with sf() as s:
        return s.scalar(select(func.count()).select_from(model))


# ---------------------------------------------------------------- validações locais


def test_validacoes_locais():
    assert cpf_checksum_ok(CPF_OK.replace(".", "").replace("-", ""))
    assert cpf_status(CPF_OK.replace(".", "").replace("-", "")) == (CPF_OK, True)
    assert cpf_status(CPF_BAD) == (CPF_BAD, False)
    assert cpf_status("123.456") == (None, False)
    assert cpf_status("111.111.111-11")[1] is False
    assert normalize_email(" Ana.Exemplo@Example.com ") == EMAIL
    assert normalize_email("ana@") is None
    assert normalize_postal_code("92000000") == "92000-000"
    assert normalize_postal_code("9200-000") is None
    assert normalize_state("rs") == "RS" and normalize_state("Rio Grande do Sul") == "RS"
    assert normalize_state("XX") is None
    assert normalize_name("Ana") is None and normalize_name("Ana da Silva2") is None
    assert normalize_name("  Ana   Exemplo da Silva ") == "Ana Exemplo da Silva"
    assert not names_differ("Ana Exemplo da Silva", "Ana Exemplo")
    assert names_differ("Ana Exemplo da Silva", "Aninha Trabalho")
    assert format_phone(WA) == "(51) 91111-0000"
    assert value_in_excerpt("cpf", CPF_OK, f"meu cpf é {CPF_OK.replace('.', '')}")
    assert not value_in_excerpt("city", "Canoas", "moro em Esteio")
    assert has_signal("moro na rua tal") and has_signal(f"cpf {CPF_OK}")
    assert not has_signal("bom dia, tudo bem?")


def _unit(text: str) -> Unit:
    from datetime import UTC, datetime

    return Unit("t1", 1, None, datetime(2026, 3, 10, tzinfo=UTC), "contato", "text", text)


def test_resposta_que_inventa_e_descartada():
    unit = _unit("moro em Canoas")
    raw = {k: None for k in ("nome_completo", "cpf", "email", "logradouro_numero",
                              "complemento", "bairro", "cep")}  # fmt: skip
    raw["cidade"] = {"valor": "Canoas", "message_id": "t1", "trecho": "moro em Canoas",
                     "confianca": 0.9}  # fmt: skip
    raw["uf"] = {"valor": "RS", "message_id": "t1", "trecho": "moro em Canoas", "confianca": 0.8}
    out = parse(json.dumps(raw), [unit])
    assert [c.field for c in out] == ["city"]  # UF deduzida: não está escrita
    raw["cidade"]["trecho"] = "moro em Canoas/RS"  # trecho que não existe na mensagem
    assert parse(json.dumps(raw), [unit]) == []
    raw["cidade"] = {**raw["cidade"], "trecho": "moro em Canoas", "message_id": "t9"}
    assert parse(json.dumps(raw), [unit]) == []


# ---------------------------------------------------------------- extração


@pytest.mark.db
def test_cpf_valido_vira_sugestao_e_cliente_nasce_sem_conferencia(session_factory, ana, oracle):
    raw_cpf = CPF_OK.replace(".", "").replace("-", "")
    oracle.facts = {
        "cpf": (raw_cpf, f"meu cpf {raw_cpf}"),
        "email": (EMAIL, EMAIL),
    }
    import_zip(
        session_factory,
        ana,
        android_named_zip(msgs("Bom dia doutora", f"meu cpf {raw_cpf}", f"email {EMAIL}")),
    )
    c = client_of(session_factory, ana)
    assert c.cpf == CPF_OK and c.email == EMAIL
    assert c.reviewed is False and c.kind == ClientKind.CLIENT
    assert c.phone == "(51) 91111-0000"
    assert c.data_origin == "Exportação de conversa"
    assert c.first_contact_at and c.last_conversation_at
    ev = evidences(session_factory, "cpf")[0]
    assert ev.status == EvidenceStatus.SUGGESTED and not ev.invalid
    assert ev.excerpt == f"meu cpf {raw_cpf}" and ev.message_id and ev.source == "text"
    with session_factory() as s:
        assert s.scalar(select(UsageLog.service)) == "registration_extraction"


@pytest.mark.db
def test_cpf_invalido_e_marcado_e_nao_usado(session_factory, ana, oracle):
    oracle.facts = {"cpf": (CPF_BAD, f"cpf: {CPF_BAD}")}
    import_zip(session_factory, ana, android_named_zip(msgs("oi", f"cpf: {CPF_BAD}")))
    assert client_of(session_factory, ana).cpf is None
    ev = evidences(session_factory, "cpf")[0]
    assert ev.invalid and ev.value == CPF_BAD
    with session_factory() as s:
        texts = [p.description for p in review.pending(s, client_of(session_factory, ana).id)]
        with pytest.raises(review.ReviewError):
            review.confirm(s, ev.id, "dra")
    assert any("CPF inválido" in t for t in texts)


@pytest.mark.db
def test_endereco_espalhado_em_varias_mensagens(session_factory, ana, oracle):
    oracle.facts = {
        "logradouro_numero": ("Rua das Acácias, 45", "Rua das Acácias, 45"),
        "complemento": ("apto 302", "apto 302"),
        "bairro": ("Jardim Fictício", "bairro Jardim Fictício"),
        "cidade": ("Canoas", "Canoas"),
        "uf": ("RS", "Canoas RS"),
        "cep": ("92000000", "cep 92000000"),
    }
    conversa = msgs(
        "boa tarde",
        "vou passar o endereço",
        "Rua das Acácias, 45",
        "apto 302",
        "bairro Jardim Fictício",
        "Canoas RS",  # sem sinal: entra como vizinha de contexto
        "cep 92000000",
        "obrigada!",
    )
    import_zip(session_factory, ana, ios_named_zip(conversa))
    c = client_of(session_factory, ana)
    assert (c.street, c.complement, c.district, c.city, c.state, c.postal_code) == (
        "Rua das Acácias, 45",
        "apto 302",
        "Jardim Fictício",
        "Canoas",
        "RS",
        "92000-000",
    )
    assert len({e.message_id for e in evidences(session_factory)}) == 5
    assert len(oracle.calls) == 1


@pytest.mark.db
def test_dados_da_foto_do_rg_ficticio(session_factory, oracle, monkeypatch):
    cid = add_contact(session_factory, saved_name="Aninha Trabalho")
    rg_text = f"REPUBLICA FEDERATIVA DO BRASIL\nNOME\nANA EXEMPLO DA SILVA\nCPF {CPF_OK}"
    monkeypatch.setattr(
        processor, "read_image", lambda *a, **k: ImageResult("RG (frente)", rg_text)
    )
    oracle.facts = {
        "nome_completo": ("Ana Exemplo da Silva", "ANA EXEMPLO DA SILVA"),
        "cpf": (CPF_OK, f"CPF {CPF_OK}"),
    }
    data = android_named_zip(
        msgs("segue meu RG", "IMG-20260310-WA0001.jpg (arquivo anexado)", author="Aninha Trabalho"),
        name="Aninha Trabalho",
        files={"IMG-20260310-WA0001.jpg": b"\xff\xd8\xff imagem ficticia"},
    )
    with session_factory() as s:
        item = imports.create_import(s, stage(data))
        authors = imports._authors(s.get(ChatImport, item.id))
        imports.confirm(s, item.id, cid, authors.index("Aninha Trabalho"))
    imports.process_imports(session_factory)
    pipeline.run_requested(session_factory)
    c = client_of(session_factory, cid)
    assert c.full_name == "Ana Exemplo da Silva" and c.cpf == CPF_OK
    name = evidences(session_factory, "full_name")[0]
    assert name.source == "document" and name.media_id
    assert name.note == "Nome do documento difere do nome salvo na agenda."
    assert 'tipo="RG (frente)"' in oracle.calls[0]
    # O texto do documento só é lido uma vez.
    extract_pending(session_factory)
    assert len(oracle.calls) == 1


@pytest.mark.db
def test_nome_do_documento_tem_preferencia_sobre_o_digitado(session_factory, ana, oracle):
    from datetime import UTC, datetime

    from tests.export_helpers import add_message

    with session_factory() as s:
        client = Client(contact_id=ana, kind=ClientKind.CLIENT, data_origin="x")
        s.add(client)
        s.commit()
    add_message(
        session_factory, ana, datetime(2026, 3, 10, 12, tzinfo=UTC), "RG",
        mtype="image",
        media={"status": MediaStatus.PROCESSED, "extracted_text": "NOME ANA EXEMPLO DA SILVA",
               "doc_description": "RG (frente)"},
    )  # fmt: skip
    add_message(
        session_factory, ana, datetime(2026, 3, 11, tzinfo=UTC), "meu nome é Ana Exemplo Souza"
    )
    oracle.facts = {"nome_completo": ("Ana Exemplo da Silva", "ANA EXEMPLO DA SILVA")}
    extract_for_contact(session_factory, ana)
    oracle.facts = {"nome_completo": ("Ana Exemplo Souza", "meu nome é Ana Exemplo Souza")}
    with session_factory() as s:
        s.get(Client, client.id).extracted_up_to_message_id = 0
        s.commit()
    extract_for_contact(session_factory, ana)
    assert len(evidences(session_factory, "full_name")) == 2
    assert client_of(session_factory, ana).full_name == "Ana Exemplo da Silva"


# ---------------------------------------------------------------- regras de gravação


@pytest.mark.db
def test_valor_confirmado_nunca_e_sobrescrito(session_factory, ana, oracle):
    primeira = msgs("oi", "moro na Rua das Acácias, 45")
    oracle.facts = {"logradouro_numero": ("Rua das Acácias, 45", "Rua das Acácias, 45")}
    import_zip(session_factory, ana, android_named_zip(primeira))
    c = client_of(session_factory, ana)
    with session_factory() as s:
        review.confirm(s, evidences(session_factory, "street")[0].id, "dra")
        review.set_reviewed(s, c.id, "dra")
    nova = msgs("doutora, me mudei: Avenida Fictícia, 900", start=60)
    oracle.facts = {"logradouro_numero": ("Avenida Fictícia, 900", "Avenida Fictícia, 900")}
    import_zip(session_factory, ana, android_named_zip(primeira + nova))
    c = client_of(session_factory, ana)
    assert c.street == "Rua das Acácias, 45"
    assert c.reviewed is True  # dado confirmado continua valendo
    with session_factory() as s:
        texts = [p.description for p in review.pending(s, c.id)]
    assert texts == [
        "O cliente informou novo valor para logradouro e número em 10/03/2026. "
        "O valor confirmado foi mantido."
    ]
    # A advogada aceita o novo: o antigo vira rejeitado (substituído).
    novo = evidences(session_factory, "street")[1]
    with session_factory() as s:
        review.confirm(s, novo.id, "dra")
    assert client_of(session_factory, ana).street == "Avenida Fictícia, 900"
    antigo = evidences(session_factory, "street")[0]
    assert antigo.status == EvidenceStatus.REJECTED and antigo.note


@pytest.mark.db
def test_reexportacao_nao_duplica_sugestoes(session_factory, ana, oracle):
    conversa = msgs("oi", f"meu email {EMAIL}")
    oracle.facts = {"email": (EMAIL, EMAIL)}
    import_zip(session_factory, ana, android_named_zip(conversa))
    assert len(oracle.calls) == 1
    import_zip(session_factory, ana, android_named_zip(conversa))  # mesma conversa
    assert len(oracle.calls) == 1  # nada novo: a IA nem é chamada
    # O mesmo valor repetido numa mensagem nova não vira segunda sugestão.
    import_zip(
        session_factory, ana, android_named_zip(conversa + msgs(f"repito: {EMAIL}", start=30))
    )
    assert len(oracle.calls) == 2
    assert len(evidences(session_factory, "email")) == 1


@pytest.mark.db
def test_rejeitada_nao_volta_depois_de_desfazer_e_reimportar(session_factory, ana, oracle):
    conversa = msgs("oi", "moro em Esteio, bairro Centro")
    oracle.facts = {"bairro": ("Centro", "bairro Centro")}
    item = import_zip(session_factory, ana, android_named_zip(conversa))
    ev = evidences(session_factory, "district")[0]
    with session_factory() as s:
        review.reject(s, ev.id, "dra")
    with session_factory() as s:
        undo_import(s, item.id, "dra")
    kept = evidences(session_factory, "district")
    assert [e.status for e in kept] == [EvidenceStatus.REJECTED]
    assert kept[0].excerpt is None and kept[0].message_id is None
    import_zip(session_factory, ana, android_named_zip(conversa))
    assert len(oracle.calls) == 2  # leu de novo as mensagens recriadas...
    assert len(evidences(session_factory, "district")) == 1  # ...sem recriar a sugestão
    assert client_of(session_factory, ana).district is None


@pytest.mark.db
def test_desfazer_remove_sugestoes_da_importacao(session_factory, ana, oracle):
    oracle.facts = {"email": (EMAIL, EMAIL)}
    item = import_zip(session_factory, ana, android_named_zip(msgs("oi", f"email {EMAIL}")))
    assert client_of(session_factory, ana).email == EMAIL
    with session_factory() as s:
        undo_import(s, item.id, "dra")
    assert evidences(session_factory) == []
    assert client_of(session_factory, ana).email is None


@pytest.mark.db
def test_correcao_manual_valida_e_confirma(session_factory, ana, oracle):
    import_zip(session_factory, ana, android_named_zip(msgs("oi", "tudo bem")))
    c = client_of(session_factory, ana)
    with session_factory() as s, pytest.raises(review.ReviewError):
        review.correct(s, c.id, "cpf", CPF_BAD, "dra")
    with session_factory() as s:
        review.correct(s, c.id, "cpf", CPF_OK.replace(".", ""), "dra")
    c = client_of(session_factory, ana)
    assert c.cpf == CPF_OK
    ev = evidences(session_factory, "cpf")[0]
    assert ev.source == "manual" and ev.status == EvidenceStatus.CONFIRMED
    with session_factory() as s:
        actions = s.scalars(select(AuditLog.action)).all()
    assert "registration_corrected" in actions


# ---------------------------------------------------------------- custo e filtro


@pytest.mark.db
def test_sem_sinal_de_cadastro_nao_chama_a_ia(session_factory, ana, oracle):
    import_zip(session_factory, ana, android_named_zip(msgs("bom dia", "tudo bem?", "até amanhã")))
    assert oracle.calls == []
    c = client_of(session_factory, ana)
    assert c is not None and c.extracted_up_to_message_id > 0


@pytest.mark.db
def test_teto_de_chamadas_deixa_o_resto_para_a_varredura(session_factory, ana, oracle, monkeypatch):
    monkeypatch.setenv("REGISTRATION_MAX_CALLS_PER_RUN", "1")
    monkeypatch.setenv("REGISTRATION_CHUNK_MAX_CHARS", "1000")
    monkeypatch.setenv("REGISTRATION_CONTEXT_MESSAGES", "0")
    get_settings.cache_clear()
    longas = [f"rua numero {i} " + "x" * 700 for i in range(3)]
    oracle.facts = {"email": (EMAIL, EMAIL)}
    import_zip(session_factory, ana, android_named_zip(msgs(*longas, f"meu email {EMAIL}")))
    assert len(oracle.calls) == 1 and client_of(session_factory, ana).email is None
    for _ in range(3):
        extract_pending(session_factory)
    assert len(oracle.calls) == 3  # um bloco por chamada, nenhum perdido ou repetido
    assert client_of(session_factory, ana).email == EMAIL


@pytest.mark.db
def test_falha_tenta_de_novo_e_depois_avisa(session_factory, ana, oracle, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.services.llm.client import LLMError

    oracle.exc = LLMError("falha fictícia")
    oracle.facts = {"email": (EMAIL, EMAIL)}
    import_zip(session_factory, ana, android_named_zip(msgs("oi", f"email {EMAIL}")))
    c = client_of(session_factory, ana)
    assert c.extract_attempts == 1 and c.extracted_up_to_message_id == 0
    later = datetime.now(UTC) + timedelta(hours=1)
    extract_pending(session_factory, now=later)
    extract_pending(session_factory, now=later + timedelta(hours=1))
    assert count(session_factory, SystemAlert) == 1
    assert client_of(session_factory, ana).extracted_up_to_message_id > 0  # bloco pulado
    oracle.exc = None
    extract_pending(session_factory, now=later + timedelta(hours=2))
    assert len(oracle.calls) == 3  # não insiste no bloco que falhou três vezes


# ---------------------------------------------------------------- visibilidade e LGPD


@pytest.mark.db
@pytest.mark.parametrize("kw", [{"classification": CLS.PERSONAL}, {"excluded": True},
                                {"classification": CLS.UNKNOWN}])  # fmt: skip
def test_contato_fora_do_assistente_nao_tem_cadastro(session_factory, oracle, kw):
    cid = add_contact(session_factory, saved_name=ANA, **kw)
    from datetime import UTC, datetime

    from tests.export_helpers import add_message

    add_message(session_factory, cid, datetime(2026, 3, 10, tzinfo=UTC), f"email {EMAIL}")
    extract_pending(session_factory)
    extract_for_contact(session_factory, cid)
    assert count(session_factory, Client) == 0 and oracle.calls == []


@pytest.mark.db
def test_lead_vira_cliente_no_cadastro(session_factory, oracle):
    cid = add_contact(session_factory, saved_name=ANA, classification=CLS.LEAD)
    extract_for_contact(session_factory, cid)
    assert client_of(session_factory, cid).kind == ClientKind.LEAD
    with session_factory() as s:
        s.get(Contact, cid).classification = CLS.CLIENT
        s.commit()
    extract_for_contact(session_factory, cid)
    assert client_of(session_factory, cid).kind == ClientKind.CLIENT


@pytest.mark.db
def test_expurgo_apaga_cadastro_e_conferido_exige_confirmacao_extra(session_factory, ana, oracle):
    oracle.facts = {"email": (EMAIL, EMAIL)}
    import_zip(session_factory, ana, android_named_zip(msgs("oi", f"email {EMAIL}")))
    c = client_of(session_factory, ana)
    with session_factory() as s:
        contact = s.get(Contact, ana)
        contact.ever_client_or_lead = False  # isola a proteção do cadastro
        s.commit()
        assert not purge.needs_extra_confirmation(s, contact)
        review.set_reviewed(s, c.id, "dra")
        assert purge.needs_extra_confirmation(s, s.get(Contact, ana))
        s.get(Contact, ana).excluded = True
        s.commit()
    assert purge.purge_due_contacts(session_factory) == 1
    assert count(session_factory, Client) == 0
    assert count(session_factory, FieldEvidence) == 0


@pytest.mark.db
def test_dados_cifrados_e_logs_sem_dado_pessoal(session_factory, ana, oracle, caplog):
    from sqlalchemy import text as sql

    oracle.facts = {
        "cpf": (CPF_OK, f"cpf {CPF_OK}"),
        "nome_completo": ("Ana Exemplo da Silva", "sou Ana Exemplo da Silva"),
    }
    caplog.set_level(logging.DEBUG)
    import_zip(
        session_factory,
        ana,
        android_named_zip(msgs("oi", "sou Ana Exemplo da Silva", f"cpf {CPF_OK}")),
    )
    with session_factory() as s:
        raw = s.execute(sql("SELECT full_name, cpf FROM clients")).one()
        ev_raw = s.execute(sql("SELECT value, excerpt FROM field_evidences")).all()
    assert all(v.startswith("gAAAA") for v in raw)
    assert all(v.startswith("gAAAA") for row in ev_raw for v in row)
    logs = "\n".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
    assert CPF_OK not in logs and "Exemplo da Silva" not in logs
    assert CPF_OK.replace(".", "").replace("-", "") not in logs
