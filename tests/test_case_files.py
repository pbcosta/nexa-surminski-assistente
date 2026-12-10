"""Registro diário e ficha do caso (etapa 07). Somente dados FICTÍCIOS.

A IA é simulada por `FakeAI`, que lê o pedido (dias e IDs das mensagens, ou a ficha
anterior e os registros novos) e devolve uma resposta no formato combinado. Ela pode
errar de propósito: citar mensagem de outro dia ou esquecer um dia do grupo.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import ClassVar
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from app.core import mailer
from app.core.config import get_settings
from app.domain.models import (
    CaseSheet,
    ChatImport,
    Client,
    ClientKind,
    Contact,
    ContactClassification,
    DailyLog,
    Media,
    MediaStatus,
    Message,
    SystemAlert,
    UsageLog,
)
from app.services import pipeline
from app.services.case_files import budget, case_sheet, daily_log, service
from app.services.case_files.days import DayInfo, DayText, Item, plan_groups
from app.services.chat_import import service as imports
from app.services.chat_import.undo import undo_import
from app.services.classification import purge
from app.services.excel.lists import areas, categories, statuses, template_lists
from app.services.llm import client as llm_client
from app.services.llm.usage import UsageRecord, estimate_cost
from app.services.media import processor
from app.services.transcription.audio import TranscriptionResult
from tests.export_helpers import (
    ANA,
    DRA,
    add_contact,
    add_message,
    android_named_zip,
    stage,
)

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("media_dir")]
TZ = ZoneInfo("America/Sao_Paulo")
NOW1 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
NOW2 = NOW1 + timedelta(hours=2)
CPF_FICTICIO = "123.456.789-00"  # dígito verificador inválido: só confere a máscara


# ---------------------------------------------------------------- IA falsa


class FakeAI:
    def __init__(self) -> None:
        self.requests: list[SimpleNamespace] = []
        self.wrong_day: set[str] = set()  # em grupo, cita mensagem do dia seguinte
        self.omit: set[str] = set()  # em grupo, esquece o dia
        self.status = "2. Em análise"
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        system = kw["system"]
        text = kw["messages"][0]["content"][0]["text"]
        kind = "daily" if "registro diário" in system[0]["text"] else "sheet"
        self.requests.append(SimpleNamespace(kind=kind, model=kw["model"], text=text, kw=kw))
        out = self._daily(text) if kind == "daily" else self._sheet(text)
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=json.dumps(out, ensure_ascii=False))],
            usage=SimpleNamespace(
                input_tokens=1000,
                output_tokens=200,
                cache_read_input_tokens=800,
                cache_creation_input_tokens=0,
            ),
        )

    def daily(self) -> list[SimpleNamespace]:
        return [r for r in self.requests if r.kind == "daily"]

    def sheets(self) -> list[SimpleNamespace]:
        return [r for r in self.requests if r.kind == "sheet"]

    @staticmethod
    def days(req: SimpleNamespace) -> list[str]:
        return re.findall(r'<dia data="([^"]+)">', req.text)

    def _daily(self, text: str) -> dict:
        days = re.findall(r'<dia data="([^"]+)">(.*?)</dia>', text, re.S)
        ids = {d: re.findall(r'id="(m\d+)"', body) for d, body in days}
        order, multi, regs = list(ids), len(ids) > 1, []
        for i, (day, mids) in enumerate(ids.items()):
            if multi and day in self.omit:
                continue
            cite = mids[:1]
            if multi and day in self.wrong_day:
                cite = ids[order[(i + 1) % len(order)]][:1]
            regs.append(
                {
                    "data": day,
                    "resumo": f"Resumo fictício do dia {day}.",
                    "assuntos": ["pensão"],
                    "documentos_recebidos": [],
                    "pendencias": [{"texto": "Enviar comprovantes", "message_ids": mids[-1:]}],
                    "fatos": [{"texto": f"Fato fictício de {day}", "message_ids": cite}],
                    "status_sugerido": self.status,
                }
            )
        return {"registros": regs}

    def _sheet(self, text: str) -> dict:
        prev_raw = re.search(r"<ficha_anterior>(.*?)</ficha_anterior>", text, re.S)[1]
        new = json.loads(re.search(r"<registros_novos>(.*?)</registros_novos>", text, re.S)[1])
        prev = None if prev_raw == "nenhuma" else json.loads(prev_raw)
        facts = list(prev["fatos"]) if prev else []
        for reg in new:
            facts += [{**f, "data": reg["data"]} for f in reg["fatos"]]
        facts.append({"texto": "Fato sem fonte real", "data": None, "message_ids": ["m999999"]})
        last = new[-1]["fatos"][0]["message_ids"] if new and new[-1]["fatos"] else []
        return {
            "area": "Família",
            "categoria": "Pensão alimentícia",
            "resumo": "\n".join(f"linha {i}" for i in range(10)),
            "resumo_message_ids": last,
            "fatos": facts,
            "valores": [],
            "partes": [],
            "documentos_recebidos": [],
            "documentos_faltantes": [{"descricao": "Comprovantes escolares", "message_ids": last}],
            "proxima_acao": {"texto": "Cliente vai enviar comprovantes", "message_ids": last},
            "status_sugerido": self.status,
        }


@pytest.fixture
def ai(monkeypatch) -> FakeAI:
    fake = FakeAI()
    monkeypatch.setattr(llm_client, "_client", lambda: fake)
    return fake


@pytest.fixture
def transcriptions(monkeypatch) -> list:
    calls = []

    def fake(*a, **k):
        calls.append(1)
        return TranscriptionResult("áudio fictício sobre a pensão da filha", 2.0, 1)

    monkeypatch.setattr(processor, "transcribe", fake)
    return calls


@pytest.fixture(autouse=True)
def _sem_cadastro(monkeypatch):
    """O cadastro (etapa 06) tem os próprios testes; aqui contamos só a etapa 07."""
    from app.services.registration import service as registration

    monkeypatch.setattr(registration, "extract", lambda *a, **k: [])


@pytest.fixture
def ana(session_factory) -> int:
    return add_contact(session_factory, saved_name=ANA)


def setenv(monkeypatch, **values) -> None:
    for key, value in values.items():
        monkeypatch.setenv(key, str(value))
    get_settings.cache_clear()


# ---------------------------------------------------------------- conversa longa

BASE = datetime(2026, 3, 10, 8, 0, tzinfo=UTC)  # 05:00 em Brasília
STEP = 150  # minutos entre mensagens: ~10 por dia, 220 mensagens em ~23 dias


def long_conversation(n: int) -> tuple[list[tuple], dict[str, bytes]]:
    """(mensagens, arquivos). Um áudio a cada 10 mensagens do contato."""
    msgs, files = [], {}
    for i in range(n):
        local = (BASE + timedelta(minutes=i * STEP)).astimezone(TZ)
        if i % 10 == 4:
            name = f"PTT-{local:%Y%m%d}-WA{i:04d}.opus"
            files[name] = b"OggS audio ficticio " + str(i).encode()
            msgs.append((i * STEP, ANA, f"‎{name} (arquivo anexado)"))
        else:
            who = ANA if i % 2 == 0 else DRA
            msgs.append((i * STEP, who, f"mensagem ficticia {i} sobre a pensão da filha"))
    return msgs, files


def zip_of(n: int) -> bytes:
    msgs, files = long_conversation(n)
    return android_named_zip(msgs, files=files)


def import_part(sf, contact_id: int, data: bytes, now: datetime, first: bool) -> ChatImport:
    with sf() as s:
        item = imports.create_import(s, stage(data))
    if first:
        with sf() as s:
            authors = imports._authors(s.get(ChatImport, item.id))
            imports.confirm(s, item.id, contact_id, authors.index(ANA))
    imports.process_imports(sf)
    pipeline.run_requested(sf, now=now)
    with sf() as s:
        return s.get(ChatImport, item.id)


def logs_by_day(sf, contact_id: int) -> dict:
    with sf() as s:
        return {
            log.day: log
            for log in s.scalars(select(DailyLog).where(DailyLog.contact_id == contact_id))
        }


def message_days(sf, contact_id: int, chat_import_id: int | None = None) -> set:
    with sf() as s:
        query = select(Message.sent_at).where(Message.contact_id == contact_id)
        if chat_import_id is not None:
            query = query.where(Message.chat_import_id == chat_import_id)
        return {at.astimezone(TZ).date() for at in s.scalars(query)}


def sheet_of(sf, contact_id: int) -> CaseSheet:
    with sf() as s:
        return s.scalar(select(CaseSheet).where(CaseSheet.contact_id == contact_id))


def test_conversa_longa_em_duas_importacoes(session_factory, ana, ai, transcriptions):
    sf = session_factory
    first = import_part(sf, ana, zip_of(120), NOW1, first=True)
    with sf() as s:
        total = s.scalar(select(func.count(Message.id)).where(Message.contact_id == ana))
    assert total == 120 and len(transcriptions) == 12

    # Um registro por DIA DE MENSAGEM (nenhum na data da importação).
    logs = logs_by_day(sf, ana)
    assert set(logs) == message_days(sf, ana)
    assert NOW1.astimezone(TZ).date() not in logs
    assert sum(log.audio_count for log in logs.values()) == 12
    # Do mais antigo para o mais recente, dias curtos agrupados.
    asked = [d for r in ai.daily() for d in FakeAI.days(r)]
    assert asked == sorted(asked, key=lambda d: datetime.strptime(d, "%d/%m/%Y"))
    assert len(ai.daily()) < len(logs) and len(ai.sheets()) == 1
    assert all(r.model == get_settings().MODEL_FAST for r in ai.daily())
    assert ai.sheets()[0].model == get_settings().MODEL_SMART

    sheet = sheet_of(sf, ana)
    content = json.loads(sheet.content)
    assert sheet.generated_at == NOW1 and sheet.suggested_status == "2. Em análise"
    assert sheet.covered_until == first.last_at
    assert len(content["resumo"].splitlines()) == 8
    assert all("m999999" not in json.dumps(f) for f in content["fatos"])  # sem fonte: fora
    assert all(f["message_ids"] for f in content["fatos"])

    # Custo registrado e ligado à importação.
    with sf() as s:
        usage = s.scalars(select(UsageLog).where(UsageLog.chat_import_id == first.id)).all()
    assert len(usage) == len(ai.requests)
    assert all(u.contact_id == ana and u.cost_usd > 0 and u.cache_read_tokens for u in usage)

    # Segunda importação: a conversa inteira de novo, com 100 mensagens a mais.
    before = {day: log.generated_at for day, log in logs.items()}
    ai.requests.clear()
    second = import_part(sf, ana, zip_of(220), NOW2, first=False)
    assert second.n_new == 100 and second.associated_by == "alias"
    new_days = message_days(sf, ana, second.id)
    redone = {datetime.strptime(d, "%d/%m/%Y").date() for r in ai.daily() for d in FakeAI.days(r)}
    assert redone == new_days  # só o dia de fronteira e os dias novos
    boundary = min(new_days)
    assert boundary in before  # o dia que já existia ganhou mensagens e foi refeito

    logs = logs_by_day(sf, ana)
    assert set(logs) == message_days(sf, ana)
    for day, stamp in before.items():
        expected = NOW2 if day == boundary else stamp
        assert logs[day].generated_at == expected
    assert len(ai.sheets()) == 1
    assert "<ficha_anterior>{" in ai.sheets()[0].text  # incremental
    sheet = sheet_of(sf, ana)
    assert sheet.generated_at == NOW2 and sheet.covered_until == second.last_at
    assert all(log.sheet_applied for log in logs.values())
    with sf() as s:
        assert s.scalar(select(func.count()).where(UsageLog.chat_import_id == second.id)) == len(
            ai.requests
        )


# ---------------------------------------------------------------- agrupamento


def three_days(sf, contact_id: int) -> list[int]:
    """Três dias seguidos com o mesmo assunto (pensão)."""
    ids = []
    for day in range(3):
        for k in range(3):
            at = datetime(2026, 4, 1 + day, 13 + k, 0, tzinfo=UTC)
            ids.append(add_message(sf, contact_id, at, f"sobre a pensão, parte {day}-{k}"))
    return ids


def test_dias_vizinhos_parecidos_citacao_de_outro_dia_refaz_sozinho(session_factory, ana, ai):
    three_days(session_factory, ana)
    ai.wrong_day = {"01/04/2026"}
    report = service.update_for_contact(session_factory, ana, NOW1)
    assert [FakeAI.days(r) for r in ai.daily()] == [
        ["01/04/2026", "02/04/2026", "03/04/2026"],
        ["01/04/2026"],  # refeito sozinho
    ]
    assert report.regrouped_days == 1 and report.logs == 3
    for day, log in logs_by_day(session_factory, ana).items():
        with session_factory() as s:
            own = {
                m.id
                for m in s.scalars(select(Message).where(Message.contact_id == ana))
                if m.sent_at.astimezone(TZ).date() == day
            }
        cited = {i for item in json.loads(log.facts) for i in item["message_ids"]}
        assert cited and cited <= own


def test_dia_esquecido_no_grupo_refaz_sozinho(session_factory, ana, ai):
    three_days(session_factory, ana)
    ai.omit = {"02/04/2026"}
    service.update_for_contact(session_factory, ana, NOW1)
    assert [FakeAI.days(r) for r in ai.daily()][1:] == [["02/04/2026"]]
    assert len(logs_by_day(session_factory, ana)) == 3


def test_validacao_estrita_e_individual():
    day = DayText(
        DayInfo(datetime(2026, 4, 1).date(), message_ids=[1, 2]),
        [Item(1, NOW1, "contato", "texto", "a"), Item(2, NOW1, "contato", "texto", "b")],
    )
    other = DayText(DayInfo(datetime(2026, 4, 2).date(), message_ids=[3]), [])
    reg = {
        "data": "01/04/2026",
        "resumo": "Resumo.",
        "assuntos": [],
        "documentos_recebidos": [],
        "pendencias": [],
        "fatos": [{"texto": "fato", "message_ids": ["m1", "m3"]}],
        "status_sugerido": "Status inventado",
    }
    raw = json.dumps({"registros": [reg]})
    strict = daily_log.validate(raw, [day, other], strict=True)
    assert strict.bad == {day.day, other.day} and not strict.results
    single = daily_log.validate(raw, [day], strict=False)
    result = single.results[day.day]
    assert result.facts == [{"texto": "fato", "message_ids": [1]}]  # citação alheia sai
    assert result.status is None  # fora da lista do template
    with pytest.raises(daily_log.InvalidLogError):
        daily_log.validate(json.dumps({"registros": []}), [day], strict=False)


def test_dia_grande_vai_sozinho_com_modelo_smart(session_factory, ana, ai, monkeypatch):
    setenv(monkeypatch, DAILY_LOG_SMART_THRESHOLD=5)
    for k in range(6):
        add_message(session_factory, ana, datetime(2026, 4, 1, 13, k, tzinfo=UTC), f"oi {k}")
    add_message(session_factory, ana, datetime(2026, 4, 2, 13, 0, tzinfo=UTC), "tchau")
    service.update_for_contact(session_factory, ana, NOW1)
    models = {tuple(FakeAI.days(r)): r.model for r in ai.daily()}
    assert models == {
        ("01/04/2026",): get_settings().MODEL_SMART,
        ("02/04/2026",): get_settings().MODEL_FAST,
    }


def test_agrupamento_respeita_tamanho_e_dias(monkeypatch):
    setenv(monkeypatch, DAILY_LOG_CHUNK_MAX_CHARS=1000, DAILY_LOG_MAX_DAYS_PER_CALL=2)

    def day(n: int, chars: int) -> DayText:
        info = DayInfo(datetime(2026, 4, n).date(), message_ids=[n])
        return DayText(info, [Item(n, NOW1, "contato", "texto", "x" * chars)])

    groups = plan_groups([day(1, 100), day(2, 100), day(3, 100), day(4, 950), day(5, 60)])
    assert [[d.day.day for d in g] for g in groups] == [[1, 2], [3], [4], [5]]


# ---------------------------------------------------------------- tetos


def test_teto_por_rodada_faz_os_mais_recentes_e_continua_nas_varreduras(
    session_factory, ana, ai, monkeypatch
):
    setenv(monkeypatch, IMPORT_MAX_LLM_CALLS=3, DAILY_LOG_MAX_DAYS_PER_CALL=1)
    for day in range(1, 7):
        add_message(session_factory, ana, datetime(2026, 4, day, 13, tzinfo=UTC), f"dia {day}")
    report = service.update_for_contact(session_factory, ana, NOW1)
    assert report.calls == 3
    assert sorted(d.day for d in logs_by_day(session_factory, ana)) == [5, 6]
    assert sheet_of(session_factory, ana).pending_days == 4
    with session_factory() as s:
        alert = s.scalar(select(SystemAlert).where(SystemAlert.code == f"daily_logs_pending:{ana}"))
    assert alert.message_pt.startswith(f"CLI-{ana:04d}: 4 dias antigos ainda sem resumo")
    assert ANA not in alert.message_pt

    service.update_pending(session_factory, NOW2)
    assert sorted(d.day for d in logs_by_day(session_factory, ana)) == [3, 4, 5, 6]
    service.update_pending(session_factory, NOW2 + timedelta(minutes=15))
    assert len(logs_by_day(session_factory, ana)) == 6
    # Do mais recente para o mais antigo entre as rodadas.
    order = [FakeAI.days(r)[0] for r in ai.daily()]
    assert order == [f"0{d}/04/2026" for d in (5, 6, 3, 4, 1, 2)]
    with session_factory() as s:
        alert = s.scalar(select(SystemAlert).where(SystemAlert.code == f"daily_logs_pending:{ana}"))
    assert alert.resolved_at is not None
    assert sheet_of(session_factory, ana).pending_days == 0
    assert len(ai.sheets()) == 3  # a ficha incorpora cada leva


def _spend(sf, usd: float) -> None:
    with sf() as s:
        s.add(
            UsageLog(
                service="teste",
                provider="anthropic",
                model="claude-haiku-5-5",
                duration_ms=1,
                success=True,
                cost_usd=usd,
            )
        )
        s.commit()


def test_teto_diario_pausa_e_avisa_a_nexa_uma_vez(session_factory, ana, ai, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send_alert", lambda subject, body: sent.append(body) or True)
    setenv(monkeypatch, LLM_DAILY_BUDGET_USD=1.0)
    add_message(session_factory, ana, datetime(2026, 4, 1, 13, tzinfo=UTC), "oi")
    now = datetime.now(UTC)
    _spend(session_factory, 1.5)
    report = service.update_pending(session_factory, now)
    assert report.paused and ai.requests == []
    service.update_pending(session_factory, now)
    service.update_for_contact(session_factory, ana, now)  # a cadeia também respeita
    assert ai.requests == [] and len(sent) == 1
    assert "US$ 1.50 de US$ 1.00" in sent[0] and ANA not in sent[0]
    with session_factory() as s:
        alerts = s.scalars(select(SystemAlert).where(SystemAlert.code.startswith("llm_budget:")))
        assert [a.kind for a in alerts] == ["technical"]


def test_teto_diario_atingido_no_meio_da_rodada(session_factory, ana, ai, monkeypatch):
    monkeypatch.setattr(mailer, "send_alert", lambda *a: True)
    setenv(monkeypatch, LLM_DAILY_BUDGET_USD=1.0, DAILY_LOG_MAX_DAYS_PER_CALL=1)
    for day in (1, 2, 3):
        add_message(session_factory, ana, datetime(2026, 4, day, 13, tzinfo=UTC), f"dia {day}")
    original = ai._create

    def expensive(**kw):
        _spend(session_factory, 2.0)  # a primeira chamada estoura o teto
        return original(**kw)

    ai.messages.create = expensive
    report = service.update_for_contact(session_factory, ana, datetime.now(UTC))
    assert report.paused and len(ai.requests) == 1
    assert sheet_of(session_factory, ana).pending_days == 2


def test_dia_novo_libera_o_teto(session_factory, monkeypatch):
    setenv(monkeypatch, LLM_DAILY_BUDGET_USD=1.0)
    monkeypatch.setattr(mailer, "send_alert", lambda *a: True)
    now = datetime.now(UTC)
    _spend(session_factory, 5)
    assert not budget.allows(session_factory, now)
    assert budget.allows(session_factory, now + timedelta(days=1))
    with session_factory() as s:
        assert s.scalar(select(SystemAlert.resolved_at)) is not None


def test_custo_estimado_pela_tabela():
    record = UsageRecord(input_tokens=1_000_000, output_tokens=100_000, cache_read_tokens=1_000_000)
    assert estimate_cost("claude-haiku-5-5", record) == pytest.approx(0.10 + 0.05 + 0.01)
    assert estimate_cost("claude-sonnet-5-5", record) == pytest.approx(2.0 + 1.0 + 0.10)
    audio = UsageRecord(audio_seconds=120, input_tokens=14, output_tokens=45)
    assert estimate_cost("gpt-transcribe", audio) == pytest.approx(0.009)  # por minuto
    tokens = UsageRecord(input_tokens=1_000_000, output_tokens=0, audio_seconds=60)
    assert estimate_cost("gpt-4o-mini-transcribe", tokens) == pytest.approx(1.25)
    assert estimate_cost("modelo-desconhecido", record) is None


# ---------------------------------------------------------------- ficha e cadastro


def test_status_sugerido_nao_substitui_o_da_advogada(session_factory, ana, ai):
    with session_factory() as s:
        contact = s.get(Contact, ana)
        s.add(
            Client(
                contact_id=ana,
                kind=ClientKind.CLIENT,
                data_origin="Exportação de conversa",
                status="5. Em andamento",
                area="Sucessões",
            )
        )
        s.commit()
        assert contact.id == ana
    three_days(session_factory, ana)
    service.update_for_contact(session_factory, ana, NOW1)
    with session_factory() as s:
        client = s.scalar(select(Client).where(Client.contact_id == ana))
    sheet = sheet_of(session_factory, ana)
    assert client.status == "5. Em andamento"  # da advogada, intocado
    assert sheet.suggested_status == "2. Em análise"
    assert client.area == "Sucessões"  # mudada pela advogada: mantida
    assert client.category == "Pensão alimentícia"  # vazia: recebe a sugestão
    assert sheet.suggested_area == "Família"
    assert client.summary.startswith("linha 0") and client.pending_items == "Comprovantes escolares"
    assert client.next_action == "Cliente vai enviar comprovantes"


def test_validacao_da_ficha():
    raw = json.dumps(
        {
            "area": "Direito de família",  # fora da lista
            "categoria": "Pensão alimentícia",
            "resumo": "\n".join(str(i) for i in range(12)),
            "resumo_message_ids": ["m1", "m77"],
            "fatos": [
                {"texto": "com fonte", "data": "05/13/20", "message_ids": ["m1"]},
                {"texto": "sem fonte", "data": None, "message_ids": ["m77"]},
            ],
            "valores": [{"descricao": "pensão", "valor": "R$ 500", "message_ids": ["m2"]}],
            "partes": [],
            "documentos_recebidos": [],
            "documentos_faltantes": [],
            "proxima_acao": {"texto": "x", "message_ids": []},
            "status_sugerido": "3. Proposta enviada",
        }
    )
    d = datetime(2026, 4, 1).date()
    result = case_sheet.validate(raw, {1, 2}, {1: d, 2: d})
    assert result.area is None and result.category == "Pensão alimentícia"
    assert result.status == "3. Proposta enviada"
    assert len(result.content["resumo"].splitlines()) == 8
    assert result.content["resumo_message_ids"] == [1]
    assert result.content["fatos"] == [
        {"texto": "com fonte", "message_ids": [1], "data": "01/04/2026"}
    ]
    assert result.content["proxima_acao"] is None


def test_lead_e_cliente_apenas(session_factory, ai):
    pessoal = add_contact(session_factory, classification=ContactClassification.PERSONAL)
    add_message(session_factory, pessoal, datetime(2026, 4, 1, 13, tzinfo=UTC), "oi")
    excluido = add_contact(session_factory, wa="5551955550000", excluded=True)
    add_message(session_factory, excluido, datetime(2026, 4, 1, 14, tzinfo=UTC), "oi")
    service.update_pending(session_factory, NOW1)
    service.update_for_contact(session_factory, pessoal, NOW1)
    assert ai.requests == []
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(DailyLog)) == 0


def test_cache_de_prompt_e_dados_mascarados(session_factory, ana, ai):
    add_message(
        session_factory, ana, datetime(2026, 4, 1, 13, tzinfo=UTC), f"meu cpf {CPF_FICTICIO}"
    )
    service.update_for_contact(session_factory, ana, NOW1)
    for req in ai.requests:
        assert req.kw["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert CPF_FICTICIO not in req.text
    assert "meu cpf [CPF]" in ai.daily()[0].text


def test_dia_espera_audio_em_leitura(session_factory, ana, ai, monkeypatch):
    setenv(monkeypatch, DAILY_LOG_MEDIA_WAIT_HOURS=6)
    at = datetime(2026, 4, 1, 13, tzinfo=UTC)
    add_message(
        session_factory,
        ana,
        at,
        mtype="audio",
        media={"status": MediaStatus.DOWNLOADED, "mime_type": "audio/ogg"},
    )
    with session_factory() as s:
        created = s.scalar(select(Media.created_at))
    service.update_for_contact(session_factory, ana, created + timedelta(hours=1))
    assert ai.daily() == [] and sheet_of(session_factory, ana).pending_days == 1
    with session_factory() as s:
        media = s.scalar(select(Media))
        media.status = MediaStatus.PROCESSED
        media.extracted_text = "áudio fictício"
        media.processed_at = created + timedelta(hours=2)
        s.commit()
    with session_factory() as s:
        assert service._queue(s, created + timedelta(hours=2), 10) == [ana]
    service.update_pending(session_factory, created + timedelta(hours=2))
    log = logs_by_day(session_factory, ana)[at.astimezone(TZ).date()]
    assert log.audio_count == 1 and 'fonte="audio"' in ai.daily()[0].text


# ---------------------------------------------------------------- desfazer e expurgo


def test_desfazer_refaz_o_dia_de_fronteira_e_limpa_a_ficha(
    session_factory, ana, ai, transcriptions
):
    sf = session_factory
    import_part(sf, ana, zip_of(60), NOW1, first=True)
    second = import_part(sf, ana, zip_of(90), NOW2, first=False)
    new_days = message_days(sf, ana, second.id)
    with sf() as s:
        removed = set(
            s.scalars(select(Message.id).where(Message.chat_import_id == second.id)).all()
        )
        undo_import(s, second.id, "advogada", now=NOW2 + timedelta(hours=1))
    content = json.loads(sheet_of(sf, ana).content)
    cited = set(case_sheet.collect_ids(content))
    assert cited and not cited & removed
    assert sheet_of(sf, ana).dirty
    remaining = message_days(sf, ana)
    assert set(logs_by_day(sf, ana)) == remaining - new_days
    ai.requests.clear()
    pipeline.run_requested(sf, now=NOW2 + timedelta(hours=2))
    assert set(logs_by_day(sf, ana)) == remaining
    redone = {d for r in ai.daily() for d in FakeAI.days(r)}
    assert redone == {f"{d:%d/%m/%Y}" for d in remaining & new_days}


def test_expurgo_apaga_ficha_e_registros_e_ficha_exige_confirmacao_extra(session_factory, ana, ai):
    three_days(session_factory, ana)
    with session_factory() as s:
        contact = s.get(Contact, ana)
        contact.ever_client_or_lead = False  # isola a proteção da ficha
        s.commit()
        assert not purge.needs_extra_confirmation(s, contact)
    service.update_for_contact(session_factory, ana, NOW1)
    with session_factory() as s:
        assert purge.needs_extra_confirmation(s, s.get(Contact, ana))
        s.get(Contact, ana).excluded = True
        s.commit()
    assert purge.purge_due_contacts(session_factory) == 1
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(DailyLog)) == 0
        assert s.scalar(select(func.count()).select_from(CaseSheet)) == 0
        assert s.scalar(select(func.count()).select_from(UsageLog)) > 0  # custo fica


def test_dados_cifrados_e_logs_sem_conteudo(session_factory, ana, ai, caplog):
    from sqlalchemy import text as sql

    caplog.set_level(logging.DEBUG)
    three_days(session_factory, ana)
    service.update_for_contact(session_factory, ana, NOW1)
    with session_factory() as s:
        raw = s.execute(sql("SELECT summary, facts FROM daily_logs")).all()
        sheet_raw = s.execute(sql("SELECT content FROM case_sheets")).scalar()
    assert raw and all("fictício" not in r.summary and "Fato" not in r.facts for r in raw)
    assert "linha" not in sheet_raw
    assert "pensão" not in caplog.text and "Resumo fictício" not in caplog.text


# ---------------------------------------------------------------- listas e painel


def test_listas_vem_do_template():
    lists = template_lists()
    assert areas() == ("Família", "Sucessões", "Trabalhista", "Outra")
    assert "Pensão alimentícia" in categories() and len(statuses()) == 9
    assert set(service.INACTIVE_STATUSES) <= set(statuses())
    assert daily_log.schema()["properties"]["registros"]["items"]["properties"]["status_sugerido"][
        "anyOf"
    ][0]["enum"] == list(lists["Status"])


def test_desatualizadas_so_casos_ativos(web, session_factory):
    ativo = add_contact(session_factory, saved_name="Bia Exemplo")
    concluido = add_contact(session_factory, wa="5551966660000", saved_name="Caio Exemplo")
    ex = add_contact(session_factory, wa="5551977770000", saved_name="Duda Exemplo")
    with session_factory() as s:
        s.add(
            Client(
                contact_id=concluido,
                kind=ClientKind.CLIENT,
                data_origin="Exportação de conversa",
                status="8. Concluído",
            )
        )
        s.add(
            Client(
                contact_id=ex, kind=ClientKind.FORMER_CLIENT, data_origin="Exportação de conversa"
            )
        )
        s.commit()
    page = web.get("/painel/desatualizadas").text
    assert f"CLI-{ativo:04d}" in page
    assert f"CLI-{concluido:04d}" not in page and f"CLI-{ex:04d}" not in page


# ---------------------------------------------------------------- e-mail


class FakeSMTP:
    instances: ClassVar[list[FakeSMTP]] = []

    def __init__(self, host, port, timeout=None, **kw):
        self.host, self.port, self.events = host, port, []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        self.events.append("starttls")

    def login(self, user, password):
        self.events.append("login")

    def send_message(self, msg):
        self.events.append(("send", msg["To"], msg["Subject"]))


def test_email_de_alerta(monkeypatch):
    import smtplib

    FakeSMTP.instances.clear()
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    setenv(monkeypatch, SMTP_HOST="", ALERT_EMAIL_TO="")
    assert mailer.send_alert("x", "y") is False and FakeSMTP.instances == []
    setenv(
        monkeypatch,
        SMTP_HOST="smtp.exemplo.invalid",
        ALERT_EMAIL_TO="alertas@exemplo.invalid",
        SMTP_USER="robo@exemplo.invalid",
        SMTP_PASSWORD="senha-ficticia",
    )
    assert mailer.send_alert("Teste", "corpo") is True
    events = FakeSMTP.instances[0].events
    assert events[:2] == ["starttls", "login"]
    assert events[2] == ("send", "alertas@exemplo.invalid", "[Assistente Surminski] Teste")


def test_contato_em_uso_fica_para_o_proximo_ciclo(session_factory, ana, ai):
    from sqlalchemy import text as sql

    add_message(session_factory, ana, datetime(2026, 4, 1, 13, tzinfo=UTC), "oi")
    with session_factory() as other:
        other.execute(sql("SELECT pg_advisory_lock(7007, :c)"), {"c": ana})
        report = service.update_for_contact(session_factory, ana, NOW1)
        assert report.contacts == 0 and ai.requests == []
        other.execute(sql("SELECT pg_advisory_unlock(7007, :c)"), {"c": ana})
    service.update_for_contact(session_factory, ana, NOW1)
    assert len(ai.daily()) == 1


def test_imagem_docker_leva_os_templates():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    assert "COPY templates ./templates" in (root / "Dockerfile").read_text()
    assert "templates" not in (root / ".dockerignore").read_text()
