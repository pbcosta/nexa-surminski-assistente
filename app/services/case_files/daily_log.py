"""Registro diário: chamada à IA e validação local da resposta (D54, D55).

Um grupo de dias vai numa chamada e volta com um registro POR DIA. A resposta só é
aceita, dia a dia, se:
- o dia estiver no grupo, uma única vez, com resumo;
- todo `message_id` citado for uma mensagem DAQUELE dia.

Num grupo com mais de um dia, qualquer dia que falhe (faltou, repetiu, citou mensagem de
outro dia ou inexistente) é refeito sozinho numa chamada própria (decisão da usuária).
Na chamada de um dia só, citações inválidas são retiradas e o item sem fonte sai; se o
dia não voltar, é erro (nova tentativa depois).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import anthropic

from app.core.config import get_settings
from app.services.case_files.days import DayText, fmt_day, is_smart, parse_ref, render_day
from app.services.excel.lists import statuses
from app.services.llm.client import LLMError, load_prompt, text_call
from app.services.llm.usage import SessionFactory

SERVICE = "daily_log"
PROMPT = "registro_diario.md"
_DATE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
MAX_TEXT = 600


class InvalidLogError(LLMError):
    """Resposta fora do formato ou sem o registro do dia."""


def _cited(text_key: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            text_key: {"type": "string"},
            "message_ids": {"type": "array", "items": {"type": "string"}},
        },
        "required": [text_key, "message_ids"],
        "additionalProperties": False,
    }


def schema() -> dict[str, Any]:
    entry = {
        "type": "object",
        "properties": {
            "data": {"type": "string"},
            "resumo": {"type": "string"},
            "assuntos": {"type": "array", "items": {"type": "string"}},
            "documentos_recebidos": {"type": "array", "items": _cited("descricao")},
            "pendencias": {"type": "array", "items": _cited("texto")},
            "fatos": {"type": "array", "items": _cited("texto")},
            "status_sugerido": {
                "anyOf": [{"type": "string", "enum": list(statuses())}, {"type": "null"}]
            },
        },
        "required": [
            "data",
            "resumo",
            "assuntos",
            "documentos_recebidos",
            "pendencias",
            "fatos",
            "status_sugerido",
        ],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"registros": {"type": "array", "items": entry}},
        "required": ["registros"],
        "additionalProperties": False,
    }


@dataclass
class LogResult:
    day: date
    summary: str
    topics: list[str]
    documents: list[dict[str, Any]]
    pending: list[dict[str, Any]]
    facts: list[dict[str, Any]]
    status: str | None


@dataclass
class GroupOutcome:
    results: dict[date, LogResult] = field(default_factory=dict)
    bad: set[date] = field(default_factory=set)


def _parse_date(value: object) -> date | None:
    match = _DATE.match(value.strip()) if isinstance(value, str) else None
    if match is None:
        return None
    try:
        return date(int(match[3]), int(match[2]), int(match[1]))
    except ValueError:
        return None


def _clean(value: object, limit: int = MAX_TEXT) -> str:
    return " ".join(str(value).split())[:limit] if isinstance(value, str) else ""


def _items(
    raw: object, key: str, allowed: set[int], strict: bool
) -> tuple[list[dict[str, Any]], bool]:
    """(itens com IDs inteiros, houve citação fora do dia)."""
    if not isinstance(raw, list):
        raise InvalidLogError("lista fora do formato")
    out, foreign = [], False
    for entry in raw:
        if not isinstance(entry, dict):
            raise InvalidLogError("item fora do formato")
        ids_raw = entry.get("message_ids")
        if not isinstance(ids_raw, list):
            raise InvalidLogError("message_ids fora do formato")
        ids = []
        for value in ids_raw:
            mid = parse_ref(value)
            if mid is None or mid not in allowed:
                foreign = True
                continue
            if mid not in ids:
                ids.append(mid)
        text = _clean(entry.get(key))
        if text and ids:  # cada afirmação guarda a mensagem de origem
            out.append({key: text, "message_ids": ids})
    return out, foreign and strict


def validate(raw: str, group: list[DayText], strict: bool) -> GroupOutcome:
    """`strict=True` (grupo): dia com citação fora dele vai para `bad`."""
    try:
        entries = json.loads(raw)["registros"]
        if not isinstance(entries, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise InvalidLogError("resposta fora do formato") from None
    by_day = {d.day: d for d in group}
    outcome = GroupOutcome()
    seen: set[date] = set()
    valid_status = set(statuses())
    for entry in entries:
        if not isinstance(entry, dict):
            raise InvalidLogError("registro fora do formato")
        day = _parse_date(entry.get("data"))
        if day not in by_day:
            continue  # dia que não estava no grupo: ignorado
        if day in seen:
            outcome.bad.add(day)  # repetido: não dá para saber qual vale
            continue
        seen.add(day)
        allowed = set(by_day[day].info.message_ids)
        documents, f1 = _items(entry.get("documentos_recebidos"), "descricao", allowed, strict)
        pending, f2 = _items(entry.get("pendencias"), "texto", allowed, strict)
        facts, f3 = _items(entry.get("fatos"), "texto", allowed, strict)
        summary = _clean(entry.get("resumo"), 1500)
        topics = [t for t in (_clean(x, 120) for x in entry.get("assuntos") or []) if t]
        status = entry.get("status_sugerido")
        if f1 or f2 or f3 or not summary:
            outcome.bad.add(day)
            continue
        outcome.results[day] = LogResult(
            day,
            summary,
            topics[:8],
            documents,
            pending,
            facts,
            status if status in valid_status else None,
        )
    outcome.bad |= {d for d in by_day if d not in outcome.results}
    for day in outcome.bad:
        outcome.results.pop(day, None)
    if not strict and outcome.bad:
        raise InvalidLogError("registro do dia ausente")
    return outcome


def model_for(group: list[DayText]) -> str:
    s = get_settings()
    return s.MODEL_SMART if is_smart(group) else s.MODEL_FAST


def request_text(group: list[DayText], contact_kind: str) -> str:
    days = ", ".join(fmt_day(d.day) for d in group)
    body = "\n".join(render_day(d) for d in group)
    return (
        f"Tipo do contato: {contact_kind}. Dias desta conversa: {days}. "
        f"Devolva exatamente {len(group)} registro(s), um por dia.\n"
        f"<conversa>\n{body}\n</conversa>"
    )


def generate(
    group: list[DayText],
    contact_kind: str,
    factory: SessionFactory | None,
    *,
    contact_id: int,
    chat_import_id: int | None,
    client: anthropic.Anthropic | None = None,
) -> tuple[GroupOutcome, str]:
    """Chama a IA para o grupo. Devolve (resultado validado, modelo usado)."""
    model = model_for(group)
    raw = text_call(
        system_prompt=load_prompt(PROMPT),
        text=request_text(group, contact_kind),
        service=SERVICE,
        session_factory=factory,
        json_schema=schema(),
        client=client,
        model=model,
        cache_system=True,
        contact_id=contact_id,
        chat_import_id=chat_import_id,
    )
    return validate(raw, group, strict=len(group) > 1), model


def as_columns(result: LogResult) -> dict[str, Any]:
    dump = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731
    return {
        "summary": result.summary,
        "topics": dump(result.topics),
        "documents": dump(result.documents),
        "pending_items": dump(result.pending),
        "facts": dump(result.facts),
        "suggested_status": result.status,
    }
