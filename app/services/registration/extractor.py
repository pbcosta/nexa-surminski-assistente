"""Chamada ao MODEL_FAST para extrair o cadastro e validação local da resposta.

A resposta só é aceita se o `trecho` existir literalmente na mensagem citada e o
valor estiver dentro do trecho. Assim a IA não consegue inventar um dado que não
está escrito (regra 5 do CLAUDE.md).
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import anthropic

from app.services.llm.client import LLMError, load_prompt, text_call
from app.services.llm.usage import SessionFactory
from app.services.registration.validation import digits, plain

SERVICE = "registration_extraction"
TZ = ZoneInfo("America/Sao_Paulo")
MAX_EXCERPT = 200

# Campo na resposta da IA → atributo do `Client`.
FIELDS: dict[str, str] = {
    "nome_completo": "full_name",
    "cpf": "cpf",
    "email": "email",
    "logradouro_numero": "street",
    "complemento": "complement",
    "bairro": "district",
    "cidade": "city",
    "uf": "state",
    "cep": "postal_code",
}
LABELS: dict[str, str] = {
    "full_name": "nome completo",
    "cpf": "CPF",
    "email": "e-mail",
    "street": "logradouro e número",
    "complement": "complemento",
    "district": "bairro",
    "city": "cidade",
    "state": "UF",
    "postal_code": "CEP",
}
_ENTRY = {
    "type": "object",
    "properties": {
        "valor": {"type": "string"},
        "message_id": {"type": "string"},
        "trecho": {"type": "string"},
        "confianca": {"type": "number"},
    },
    "required": ["valor", "message_id", "trecho", "confianca"],
    "additionalProperties": False,
}
SCHEMA = {
    "type": "object",
    "properties": {name: {"anyOf": [_ENTRY, {"type": "null"}]} for name in FIELDS},
    "required": list(FIELDS),
    "additionalProperties": False,
}


class InvalidExtractionError(LLMError):
    """Resposta fora do formato combinado."""


@dataclass(frozen=True)
class Unit:
    """Um texto enviado à IA: mensagem digitada, transcrição ou documento lido."""

    uid: str
    message_id: int
    media_id: int | None
    sent_at: datetime
    author: str  # contato | escritorio
    source: str  # text | audio | document
    text: str
    doc_type: str | None = None


@dataclass(frozen=True)
class Candidate:
    field: str  # atributo do Client
    value: str
    unit: Unit
    excerpt: str
    confidence: float


_SOURCE_PT = {"text": "texto", "audio": "audio", "document": "documento"}


def render(units: list[Unit]) -> str:
    rows = []
    for u in units:
        attrs = (
            f'id="{u.uid}" data="{u.sent_at.astimezone(TZ):%d/%m/%Y %H:%M}" '
            f'autor="{u.author}" fonte="{_SOURCE_PT[u.source]}"'
        )
        if u.doc_type:
            attrs += f' tipo="{html.escape(u.doc_type)}"'
        rows.append(f"<m {attrs}>{html.escape(u.text, quote=False)}</m>")
    return "<conversa>\n" + "\n".join(rows) + "\n</conversa>"


def _clean_excerpt(value: str) -> str:
    return html.unescape(value).strip().strip("\"'“”").strip(".… ").strip()


def _words(value: str) -> list[str]:
    return re.findall(r"\w+", plain(value))


def value_in_excerpt(field: str, value: str, excerpt: str) -> bool:
    if field in ("cpf", "postal_code"):
        number = digits(value)
        return bool(number) and number in digits(excerpt)
    if field == "email":
        return value.strip().lower() in excerpt.lower()
    words = _words(value)
    return bool(words) and all(
        re.search(rf"\b{re.escape(w)}\b", plain(excerpt)) is not None for w in words
    )


def parse(raw: str, units: list[Unit]) -> list[Candidate]:
    """Converte a resposta em candidatos e descarta o que não está escrito."""
    try:
        data = json.loads(raw)
        entries = {name: data[name] for name in FIELDS}
    except (ValueError, KeyError, TypeError):
        raise InvalidExtractionError("resposta fora do formato") from None
    by_uid = {u.uid: u for u in units}
    out = []
    for name, entry in entries.items():
        if entry is None:
            continue
        try:
            value = html.unescape(entry["valor"]).strip()
            uid, excerpt, confidence = entry["message_id"], entry["trecho"], entry["confianca"]
        except (KeyError, TypeError):
            raise InvalidExtractionError("campo fora do formato") from None
        if isinstance(confidence, bool) or not isinstance(confidence, int | float):
            raise InvalidExtractionError("confiança inválida")
        unit = by_uid.get(uid) if isinstance(uid, str) else None
        excerpt = _clean_excerpt(excerpt) if isinstance(excerpt, str) else ""
        field = FIELDS[name]
        if (
            unit is None
            or not value
            or not excerpt
            or plain(excerpt) not in plain(unit.text)
            or not value_in_excerpt(field, value, excerpt)
        ):
            continue  # não está escrito onde a IA disse: descartado
        out.append(
            Candidate(field, value, unit, excerpt[:MAX_EXCERPT], min(max(float(confidence), 0), 1))
        )
    return out


def extract(
    units: list[Unit],
    session_factory: SessionFactory | None,
    client: anthropic.Anthropic | None = None,
) -> list[Candidate]:
    raw = text_call(
        system_prompt=load_prompt("extrair_cadastro.md"),
        text=render(units),
        service=SERVICE,
        session_factory=session_factory,
        json_schema=SCHEMA,
        client=client,
    )
    return parse(raw, units)
