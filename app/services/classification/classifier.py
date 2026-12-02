"""Chamada ao modelo e validação local da resposta."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

import anthropic

from app.core.logging import mask_text
from app.domain.models import ContactClassification
from app.services.chat_import.parser import normalize_text
from app.services.classification.sample import Sample
from app.services.llm.client import LLMError, load_prompt, text_call
from app.services.llm.usage import SessionFactory

SERVICE = "contact_classification"
MAX_REASON = 120
GENERIC_REASON = "Motivo omitido por conter dado pessoal."

CLASSES = {
    "cliente": ContactClassification.CLIENT,
    "lead": ContactClassification.LEAD,
    "pessoal": ContactClassification.PERSONAL,
    "fornecedor_ou_outro": ContactClassification.SUPPLIER_OTHER,
    "incerto": ContactClassification.UNCERTAIN,
}
_SCHEMA = {
    "type": "object",
    "properties": {
        "classe": {"type": "string", "enum": list(CLASSES)},
        "confianca": {"type": "number"},
        "motivo_curto": {"type": "string"},
    },
    "required": ["classe", "confianca", "motivo_curto"],
    "additionalProperties": False,
}


class InvalidVerdictError(LLMError):
    """Resposta fora do formato combinado."""


@dataclass(frozen=True)
class Verdict:
    classification: ContactClassification
    confidence: float
    reason: str


def safe_reason(reason: str, names: list[str | None]) -> str:
    """Motivo sem dado pessoal: mascara, limita e descarta se citar o nome do contato."""
    masked = mask_text(" ".join(reason.split()))
    words = set(re.findall(r"\w+", normalize_text(masked)))
    for name in names:
        if any(len(w) >= 3 and w in words for w in re.findall(r"\w+", normalize_text(name or ""))):
            return GENERIC_REASON
    if any(ch.isdigit() for ch in masked) or "[" in masked:
        return GENERIC_REASON
    return masked[:MAX_REASON]


def parse_verdict(raw: str, names: list[str | None]) -> Verdict:
    try:
        data = json.loads(raw)
        cls = CLASSES[data["classe"]]
        confidence = data["confianca"]
        reason = data["motivo_curto"]
    except (ValueError, KeyError, TypeError):
        raise InvalidVerdictError("resposta fora do formato") from None
    if isinstance(confidence, bool) or not isinstance(confidence, int | float):
        raise InvalidVerdictError("confiança inválida")
    if not 0 <= confidence <= 1 or not isinstance(reason, str):
        raise InvalidVerdictError("resposta fora dos limites")
    return Verdict(cls, float(confidence), safe_reason(reason, names))


def classify(
    sample: Sample,
    names: list[str | None],
    session_factory: SessionFactory | None,
    client: anthropic.Anthropic | None = None,
) -> Verdict:
    raw = text_call(
        system_prompt=load_prompt("classificar_contato.md"),
        text=sample.text,
        service=SERVICE,
        session_factory=session_factory,
        json_schema=_SCHEMA,
        client=client,
    )
    return parse_verdict(raw, names)
