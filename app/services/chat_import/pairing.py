"""Pareamento um a um entre mensagens exportadas e mensagens já gravadas.

Chave aproximada: direção + horário (±1 min) + texto normalizado; mídia usa o
hash do arquivo ou o tipo. Cada mensagem gravada atende a no máximo uma
exportada: dois "ok" reais no mesmo minuto continuam dois.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.domain.models import Message, MessageDirection
from app.services.chat_import.parser import normalize_text

WINDOW = timedelta(seconds=60)
DELETED = "deleted"  # "Mensagem apagada" no texto exportado
PLACEHOLDER = "media_placeholder"
MEDIA_TYPES = frozenset({"audio", "voice", "image", "video", "document", "sticker", PLACEHOLDER})


@dataclass(frozen=True)
class Incoming:
    direction: MessageDirection
    sent_at: datetime
    type: str  # "text", tipo de mídia ou PLACEHOLDER (tipo desconhecido)
    text: str | None
    sha256: str | None = None

    @property
    def is_media(self) -> bool:
        return self.type in MEDIA_TYPES


def _kind(value: str) -> str:
    return "audio" if value == "voice" else value


def _type_ok(a: str, b: str) -> bool:
    if a not in MEDIA_TYPES or b not in MEDIA_TYPES:
        return False
    return PLACEHOLDER in (a, b) or _kind(a) == _kind(b)


def _same_minute(a: datetime, b: datetime) -> bool:
    return a.replace(second=0, microsecond=0) == b.replace(second=0, microsecond=0)


def pair(incoming: Sequence[Incoming], existing: Sequence[Message]) -> dict[int, Message]:
    """Índice em `incoming` → mensagem gravada correspondente."""
    ordered = sorted(existing, key=lambda m: (m.sent_at, m.id))
    used: set[int] = set()
    result: dict[int, Message] = {}
    texts = {
        m.id: {normalize_text(t) for t in (m.text, m.original_text) if t is not None}
        for m in ordered
    }
    hashes = {m.id: {x.file_sha256 for x in m.media if x.file_sha256} for m in ordered}

    def content_ok(item: Incoming, msg: Message) -> bool:
        if msg.deleted_at is not None or item.type == DELETED:
            return False
        if item.is_media:
            # Dois arquivos conhecidos e diferentes nunca são a mesma mensagem.
            if item.sha256 and hashes[msg.id] and item.sha256 not in hashes[msg.id]:
                return False
            return _type_ok(item.type, msg.type)
        return msg.type not in MEDIA_TYPES and normalize_text(item.text) in texts[msg.id]

    def hash_ok(item: Incoming, msg: Message) -> bool:
        return msg.deleted_at is None and bool(item.sha256) and item.sha256 in hashes[msg.id]

    def deleted_ok(item: Incoming, msg: Message) -> bool:
        # Conteúdo apagado não volta: a exportada "ocupa" a mensagem apagada (D16).
        if msg.deleted_at is None:
            return False
        if item.type == DELETED:
            return True
        return _type_ok(item.type, msg.type) if item.is_media else msg.type not in MEDIA_TYPES

    def marker_ok(item: Incoming, msg: Message) -> bool:
        return item.type == DELETED and deleted_ok(item, msg)

    passes = (
        (marker_ok, False),
        (hash_ok, False),
        (content_ok, True),
        (content_ok, False),
        (deleted_ok, True),
        (deleted_ok, False),
    )
    for matches, same_minute in passes:
        start = 0
        for i, item in sorted(enumerate(incoming), key=lambda p: (p[1].sent_at, p[0])):
            while start < len(ordered) and ordered[start].sent_at < item.sent_at - WINDOW:
                start += 1
            if i in result:
                continue
            for msg in ordered[start:]:
                if msg.sent_at > item.sent_at + WINDOW:
                    break
                if msg.id in used or msg.direction != item.direction:
                    continue
                if same_minute and not _same_minute(msg.sent_at, item.sent_at):
                    continue
                if matches(item, msg):
                    used.add(msg.id)
                    result[i] = msg
                    break
    return result
