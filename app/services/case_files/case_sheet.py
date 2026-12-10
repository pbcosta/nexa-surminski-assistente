"""Ficha do caso: atualização incremental com MODEL_SMART (D54).

Entrada: a ficha anterior (JSON) e os registros diários ainda não incorporados. A
resposta é validada no código:
- área, categoria e status só valem se forem EXATAMENTE valores da aba `Listas`;
- toda afirmação (fato, valor, parte, documento, próxima ação) precisa citar mensagens
  conhecidas (as da ficha anterior ou as dos registros novos) e ainda existentes; a que
  ficar sem fonte é descartada;
- resumo com no máximo 8 linhas; datas no formato DD/MM/AAAA.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

import anthropic

from app.core.config import get_settings
from app.domain.models import DailyLog
from app.services.case_files.days import fmt_day, parse_ref, ref
from app.services.excel.lists import areas, categories, in_list, statuses
from app.services.llm.client import LLMError, load_prompt, text_call
from app.services.llm.usage import SessionFactory

SERVICE = "case_sheet"
PROMPT = "ficha_caso.md"
MAX_SUMMARY_LINES = 8
MAX_TEXT = 600
_DATE = re.compile(r"^\d{2}/\d{2}/\d{4}$")

# Lista → (campo de texto, tem data).
LISTS: dict[str, tuple[str, bool]] = {
    "fatos": ("texto", True),
    "valores": ("descricao", False),
    "partes": ("descricao", False),
    "documentos_recebidos": ("descricao", True),
    "documentos_faltantes": ("descricao", False),
}


class InvalidSheetError(LLMError):
    """Resposta fora do formato combinado."""


def _nullable_enum(options: tuple[str, ...]) -> dict[str, Any]:
    return {"anyOf": [{"type": "string", "enum": list(options)}, {"type": "null"}]}


def _ids() -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string"}}


def schema() -> dict[str, Any]:
    lists: dict[str, Any] = {}
    for name, (key, dated) in LISTS.items():
        props: dict[str, Any] = {key: {"type": "string"}, "message_ids": _ids()}
        if name == "valores":
            props["valor"] = {"type": "string"}
        if dated:
            props["data"] = {"anyOf": [{"type": "string"}, {"type": "null"}]}
        lists[name] = {
            "type": "array",
            "items": {
                "type": "object",
                "properties": props,
                "required": list(props),
                "additionalProperties": False,
            },
        }
    next_action = {
        "type": "object",
        "properties": {"texto": {"type": "string"}, "message_ids": _ids()},
        "required": ["texto", "message_ids"],
        "additionalProperties": False,
    }
    props = {
        "area": _nullable_enum(areas()),
        "categoria": _nullable_enum(categories()),
        "resumo": {"type": "string"},
        "resumo_message_ids": _ids(),
        **lists,
        "proxima_acao": {"anyOf": [next_action, {"type": "null"}]},
        "status_sugerido": _nullable_enum(statuses()),
    }
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


@dataclass
class SheetResult:
    content: dict[str, Any]  # JSON gravado (IDs inteiros)
    area: str | None
    category: str | None
    status: str | None


# ---------------------------------------------------------------- entrada


def _with_refs(value: Any) -> Any:
    """Converte `message_ids` inteiros em "m123" para mostrar à IA."""
    if isinstance(value, dict):
        return {
            k: [ref(i) for i in v] if k.endswith("message_ids") else _with_refs(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_with_refs(v) for v in value]
    return value


def render_log(log: DailyLog) -> dict[str, Any]:
    return _with_refs(
        {
            "data": fmt_day(log.day),
            "resumo": log.summary,
            "assuntos": json.loads(log.topics),
            "documentos_recebidos": json.loads(log.documents),
            "pendencias": json.loads(log.pending_items),
            "fatos": json.loads(log.facts),
            "status_sugerido": log.suggested_status,
            "audios_transcritos": log.audio_count,
        }
    )


def request_text(previous: dict[str, Any] | None, logs: list[DailyLog], contact_kind: str) -> str:
    prev = json.dumps(_with_refs(previous), ensure_ascii=False) if previous else "nenhuma"
    new = json.dumps([render_log(x) for x in logs], ensure_ascii=False)
    return (
        f"Tipo do contato: {contact_kind}.\n"
        f"<ficha_anterior>{prev}</ficha_anterior>\n"
        f"<registros_novos>{new}</registros_novos>"
    )


def known_ids(previous: dict[str, Any] | None, logs: list[DailyLog]) -> set[int]:
    ids: set[int] = set(collect_ids(previous or {}))
    for log in logs:
        for column in (log.documents, log.pending_items, log.facts):
            ids |= {i for item in json.loads(column) for i in item.get("message_ids", [])}
    return ids


def collect_ids(value: Any) -> list[int]:
    if isinstance(value, dict):
        out = []
        for k, v in value.items():
            if k.endswith("message_ids") and isinstance(v, list):
                out += [i for i in v if isinstance(i, int)]
            else:
                out += collect_ids(v)
        return out
    if isinstance(value, list):
        return [i for v in value for i in collect_ids(v)]
    return []


# ---------------------------------------------------------------- validação


def _clean(value: object, limit: int = MAX_TEXT) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _refs(raw: object, allowed: set[int]) -> list[int]:
    if not isinstance(raw, list):
        raise InvalidSheetError("message_ids fora do formato")
    out = []
    for value in raw:
        mid = parse_ref(value)
        if mid is not None and mid in allowed and mid not in out:
            out.append(mid)
    return out


def _date(value: object, fallback: date | None) -> str | None:
    if isinstance(value, str) and _DATE.match(value.strip()):
        return value.strip()
    return fmt_day(fallback) if fallback else None


def validate(raw: str, allowed: set[int], day_of: dict[int, date]) -> SheetResult:
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise TypeError
    except (ValueError, TypeError):
        raise InvalidSheetError("resposta fora do formato") from None
    content: dict[str, Any] = {}
    summary_lines = [
        line.strip() for line in str(data.get("resumo") or "").splitlines() if line.strip()
    ]
    content["resumo"] = "\n".join(summary_lines[:MAX_SUMMARY_LINES])[:2000]
    content["resumo_message_ids"] = _refs(data.get("resumo_message_ids") or [], allowed)
    for name, (key, dated) in LISTS.items():
        items = data.get(name)
        if not isinstance(items, list):
            raise InvalidSheetError("lista fora do formato")
        kept = []
        for entry in items:
            if not isinstance(entry, dict):
                raise InvalidSheetError("item fora do formato")
            ids = _refs(entry.get("message_ids"), allowed)
            text = _clean(entry.get(key))
            if not ids or not text:
                continue  # afirmação sem fonte não entra na ficha
            item: dict[str, Any] = {key: text, "message_ids": ids}
            if name == "valores":
                item["valor"] = _clean(entry.get("valor"), 120)
            if dated:
                first = min((day_of[i] for i in ids if i in day_of), default=None)
                item["data"] = _date(entry.get("data"), first)
            kept.append(item)
        content[name] = kept
    action = data.get("proxima_acao")
    content["proxima_acao"] = None
    if isinstance(action, dict):
        text, ids = _clean(action.get("texto")), _refs(action.get("message_ids") or [], allowed)
        if text and ids:
            content["proxima_acao"] = {"texto": text, "message_ids": ids}
    result = SheetResult(
        content,
        in_list(data.get("area"), areas()),
        in_list(data.get("categoria"), categories()),
        in_list(data.get("status_sugerido"), statuses()),
    )
    content["area"], content["categoria"] = result.area, result.category
    content["status_sugerido"] = result.status
    return result


def generate(
    previous: dict[str, Any] | None,
    logs: list[DailyLog],
    contact_kind: str,
    allowed: set[int],
    day_of: dict[int, date],
    factory: SessionFactory | None,
    *,
    contact_id: int,
    chat_import_id: int | None,
    client: anthropic.Anthropic | None = None,
) -> SheetResult:
    raw = text_call(
        system_prompt=load_prompt(PROMPT),
        text=request_text(previous, logs, contact_kind),
        service=SERVICE,
        session_factory=factory,
        json_schema=schema(),
        client=client,
        model=get_settings().MODEL_SMART,
        effort="medium",
        cache_system=True,
        contact_id=contact_id,
        chat_import_id=chat_import_id,
    )
    return validate(raw, allowed, day_of)


# ---------------------------------------------------------------- desfazer


def strip_ids(content: dict[str, Any], removed: set[int]) -> dict[str, Any]:
    """Tira as mensagens removidas; a afirmação que fica sem fonte sai da ficha."""
    content = dict(content)
    content["resumo_message_ids"] = [
        i for i in content.get("resumo_message_ids", []) if i not in removed
    ]
    for name in LISTS:
        kept = []
        for item in content.get(name, []):
            ids = [i for i in item.get("message_ids", []) if i not in removed]
            if ids:
                kept.append({**item, "message_ids": ids})
        content[name] = kept
    action = content.get("proxima_acao")
    if action:
        ids = [i for i in action.get("message_ids", []) if i not in removed]
        content["proxima_acao"] = {**action, "message_ids": ids} if ids else None
    return content
