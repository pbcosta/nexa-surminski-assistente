"""Amostra da conversa enviada ao classificador.

É a ÚNICA função que monta o texto enviado à IA nesta etapa. CPF, e-mail e telefone
são mascarados com a mesma regra do filtro de logs, ANTES de qualquer corte (um corte
poderia partir um CPF e escapar da regra). Só texto digitado e nome do perfil: nunca
transcrições nem textos de documentos (D20).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.core.config import get_settings
from app.core.logging import mask_text
from app.domain.models import Message, MessageDirection

MAX_MESSAGE_CHARS = 600
MAX_NAME_CHARS = 80
# Textos montados pelo sistema (endereço, contato compartilhado): não ajudam a decidir.
SKIPPED_TYPES = frozenset({"location", "contacts", "reaction", "unsupported", "system"})
_GAP = "[...]"


@dataclass(frozen=True)
class Sample:
    text: str
    n_messages: int


def has_text(message: Message) -> bool:
    return (
        message.deleted_at is None
        and message.type not in SKIPPED_TYPES
        and bool(message.text and message.text.strip())
    )


def _safe(value: str, limit: int) -> str:
    """Mascara, achata numa linha (ninguém forja um turno) e só então corta."""
    flat = re.sub(r"\s+", " ", mask_text(value)).strip()
    flat = mask_text(flat).replace("<", "‹").replace(">", "›")
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _line(message: Message) -> str:
    who = "contato" if message.direction == MessageDirection.IN else "escritorio"
    return f"{who}: {_safe(message.text or '', MAX_MESSAGE_CHARS)}"


def build_sample(messages: Sequence[Message], profile_name: str | None) -> Sample:
    """`messages` em ordem cronológica."""
    settings = get_settings()
    usable = [m for m in messages if has_text(m)]
    n_first, n_last = settings.CLASSIFY_SAMPLE_FIRST, settings.CLASSIFY_SAMPLE_LAST
    if len(usable) > n_first + n_last:
        first, last = usable[:n_first], usable[-n_last:]
    else:
        cut = min(n_first, max(0, len(usable) - n_last))
        first, last = usable[:cut], usable[cut:]
    if not usable:
        return Sample("", 0)

    name = _safe(profile_name or "", MAX_NAME_CHARS)
    head = f"Nome do perfil: {name or '(sem nome)'}\n<conversa>\n"
    tail = "\n</conversa>"
    budget = settings.CLASSIFY_SAMPLE_MAX_CHARS - len(head) - len(tail) - len(_GAP) - 2

    start: list[str] = []
    used = 0
    for line in map(_line, first):
        if used + len(line) + 1 > budget // 3:
            break
        start.append(line)
        used += len(line) + 1
    end: list[str] = []
    for line in map(_line, reversed(last)):  # as mais recentes têm prioridade
        room = budget - used - 1
        if len(line) > room:
            if not end and room > 0:
                end.append(line[:room])
            break
        end.append(line)
        used += len(line) + 1
    end.reverse()
    n = len(start) + len(end)
    gap = [_GAP] if start and n < len(usable) else []
    return Sample(head + "\n".join(start + gap + end) + tail, n)
