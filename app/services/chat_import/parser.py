"""Parser do texto exportado (PT-BR, Android e iOS). Função pura.

O formato é definido pela primeira linha com cabeçalho e vale para o arquivo
inteiro. Linha sem cabeçalho continua a mensagem anterior. Formato não
reconhecido é erro: nunca há importação parcial.
Limite conhecido: uma linha digitada pelo cliente que imite exatamente um
cabeçalho do mesmo formato não pode ser distinguida de uma mensagem.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from app.services.chat_import.errors import ImportRefusedError

TZ = ZoneInfo("America/Sao_Paulo")
Kind = Literal["text", "media", "omitted", "deleted"]

_INVISIBLE = re.compile("[‎‏‪-‮⁦-⁩﻿]")
_DATE = r"(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})"
_TIME = r"(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s?([AaPp])\.?\s?[Mm]\.?)?"
_HEADERS = {
    "android": re.compile(rf"^{_DATE},?\s{_TIME}\s-\s(.*)$"),
    "ios": re.compile(rf"^\[{_DATE},?\s{_TIME}\]\s?(.*)$"),
}
_ATTACHED_ANDROID = re.compile(r"^(.+\.\w{1,5}) \((?:arquivo anexado|file attached)\)$")
_ATTACHED_IOS = re.compile(r"<(?:anexado|attached):\s*([^<>\n]+?)\s*>")
_OMITTED = re.compile(
    r"^<?(?:(?:m[ií]dia|imagem|foto|[áa]udio|v[íi]deo|documento|figurinha|sticker|gif)"
    r"\s(?:ocult|omit)\w+|media omitted)>?$",
    re.IGNORECASE,
)
_OMITTED_TYPES = {
    "imagem": "image", "foto": "image", "áudio": "audio", "audio": "audio",
    "vídeo": "video", "video": "video", "documento": "document",
    "figurinha": "sticker", "sticker": "sticker",
}  # fmt: skip
_DELETED = re.compile(
    r"^(?:(?:esta |essa )?mensagem (?:foi )?apagada|você apagou esta mensagem|"
    r"mensagem apagada por .+)\.?$",
    re.IGNORECASE,
)
_EDITED = re.compile(r"\s*<mensagem editada>\s*$", re.IGNORECASE)
# No iOS, avisos do sistema vêm com autor; no Android, sem autor.
_SYSTEM = re.compile(
    r"protegidas? com a criptografia|código de segurança .*mud|mudou (?:de|o) número|"
    r"mensagens temporárias|(?:bloqueou|desbloqueou) est[ea] contato",
    re.IGNORECASE,
)
_GROUP = re.compile(
    r"(?:criou|adicionou|removeu|saiu|entrou|mudou)\b.*\bgrupo\b|\bgrupo\b.*\bcriado\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedMessage:
    author: str
    sent_at: datetime  # UTC
    minute_only: bool
    kind: Kind
    text: str | None = None
    attachment: str | None = None
    media_type: str | None = None  # só em "omitted", quando o texto informa


@dataclass
class ParsedChat:
    export_format: str
    messages: list[ParsedMessage] = field(default_factory=list)
    ignored_system: int = 0

    @property
    def authors(self) -> list[str]:
        return list(dict.fromkeys(m.author for m in self.messages))


def _clean(value: str) -> str:
    return _INVISIBLE.sub("", value).replace(" ", " ").replace(" ", " ")


def normalize_text(value: str | None) -> str:
    """Forma comparável do texto (deduplicação)."""
    text = unicodedata.normalize("NFC", _clean(value or ""))
    return " ".join(text.split()).casefold()


def _timestamp(g: tuple[str | None, ...]) -> tuple[datetime, bool]:
    day, month, year, hour, minute, second, half = g
    y, h = int(year or 0), int(hour or 0)
    if y < 100:
        y += 2000
    if half:
        if not 1 <= h <= 12:
            raise ImportRefusedError("O formato de hora da conversa não foi reconhecido.")
        h = h % 12 + (12 if half.lower() == "p" else 0)
    try:
        local = datetime(
            y, int(month or 0), int(day or 0), h, int(minute or 0), int(second or 0), tzinfo=TZ
        )
    except ValueError:
        raise ImportRefusedError(
            "O formato de data da conversa não foi reconhecido (esperado: dia/mês/ano)."
        ) from None
    return local.astimezone(UTC), second is None


def _build(author: str, at: datetime, minute_only: bool, body: str, fmt: str) -> ParsedMessage:
    def make(kind: Kind, **kw) -> ParsedMessage:
        return ParsedMessage(author, at, minute_only, kind, **kw)

    body = _EDITED.sub("", body).strip()
    if _DELETED.match(body):
        return make("deleted")
    if _OMITTED.match(body):
        word = body.strip("<>").split()[0].lower()
        return make("omitted", media_type=_OMITTED_TYPES.get(word))
    if fmt == "android":
        first, _, rest = body.partition("\n")
        if m := _ATTACHED_ANDROID.match(first.strip()):
            return make("media", attachment=m.group(1).strip(), text=rest.strip() or None)
    elif m := _ATTACHED_IOS.search(body):
        caption = (body[: m.start()] + body[m.end() :]).strip()
        return make("media", attachment=m.group(1), text=caption or None)
    return make("text", text=body)


def parse_chat(raw: str) -> ParsedChat:
    fmt: str | None = None
    blocks: list[tuple[datetime, bool, list[str]]] = []
    # Só quebras de linha reais: splitlines() também quebraria em U+2028 etc.
    for raw_line in raw.replace("\r\n", "\n").split("\n"):
        line = _clean(raw_line)
        if fmt is None:
            fmt = next((f for f, rx in _HEADERS.items() if rx.match(line)), None)
            if fmt is None:
                if line.strip():
                    raise ImportRefusedError("O formato da conversa não foi reconhecido.")
                continue
        if m := _HEADERS[fmt].match(line):
            *when, rest = m.groups()
            at, minute_only = _timestamp(tuple(when))
            blocks.append((at, minute_only, [rest]))
        else:
            blocks[-1][2].append(line)
    if fmt is None:
        raise ImportRefusedError("O formato da conversa não foi reconhecido.")

    chat = ParsedChat(fmt)
    for at, minute_only, lines in blocks:
        first = lines[0]
        author, sep, text = first.partition(": ")
        if not sep and first.endswith(":"):
            author, sep, text = first[:-1], ":", ""
        body = "\n".join([text, *lines[1:]])
        if not sep or _SYSTEM.search(text):
            if _GROUP.search(first):
                raise ImportRefusedError("Conversas de grupo não podem ser importadas.")
            chat.ignored_system += 1
            continue
        msg = _build(author.strip(), at, minute_only, body, fmt)
        if msg.kind == "text" and not msg.text:
            chat.ignored_system += 1
            continue
        chat.messages.append(msg)
    if len(chat.authors) > 2:
        raise ImportRefusedError("Conversas de grupo não podem ser importadas.")
    if not chat.messages:
        raise ImportRefusedError("A conversa não tem mensagens.")
    return chat


# ---------------------------------------------------------------- tipo do anexo

_EXT: dict[str, tuple[str, str]] = {
    "opus": ("audio", "audio/ogg"),
    "ogg": ("audio", "audio/ogg"),
    "m4a": ("audio", "audio/mp4"),
    "mp3": ("audio", "audio/mpeg"),
    "aac": ("audio", "audio/aac"),
    "amr": ("audio", "audio/amr"),
    "wav": ("audio", "audio/wav"),
    "jpg": ("image", "image/jpeg"),
    "jpeg": ("image", "image/jpeg"),
    "png": ("image", "image/png"),
    "webp": ("sticker", "image/webp"),
    "mp4": ("video", "video/mp4"),
    "mov": ("video", "video/quicktime"),
    "3gp": ("video", "video/3gpp"),
    "pdf": ("document", "application/pdf"),
}


def attachment_type(name: str) -> tuple[str, str]:
    """(tipo da mensagem, MIME) pela extensão do anexo."""
    ext = name.rsplit(".", 1)[-1].lower()
    return _EXT.get(ext, ("document", "application/octet-stream"))
