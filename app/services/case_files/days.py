"""Dias de mensagem de um contato: quais mudaram, quais estão prontos e o texto do dia.

- O dia é o da MENSAGEM no fuso de São Paulo, nunca o da importação.
- `fingerprint`: hash dos IDs das mensagens do dia e das mídias já lidas. Se uma
  importação posterior traz mais mensagens daquele dia, se um áudio é transcrito depois
  ou se "Desfazer" tira mensagens, o hash muda e o registro do dia é refeito.
- Um dia com áudio ou documento ainda em leitura espera até `DAILY_LOG_MEDIA_WAIT_HOURS`
  (para não pagar duas vezes pelo mesmo dia).
- Texto para a IA: CPF, e-mail e telefone mascarados (o resumo não precisa deles).
"""

from __future__ import annotations

import hashlib
import html
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import mask_text
from app.domain.models import Media, MediaStatus, Message, MessageDirection

TZ = ZoneInfo("America/Sao_Paulo")
_IN_PROGRESS = (MediaStatus.PENDING, MediaStatus.DOWNLOADED)
_KIND_PT = {
    "image": "foto",
    "sticker": "figurinha",
    "video": "vídeo",
    "document": "documento",
    "audio": "áudio",
    "voice": "áudio",
}


def local_day(at: datetime) -> date:
    return at.astimezone(TZ).date()


def fmt_day(day: date) -> str:
    return f"{day:%d/%m/%Y}"


def ref(message_id: int) -> str:
    """ID de mensagem como a IA o vê e o cita."""
    return f"m{message_id}"


def parse_ref(value: object) -> int | None:
    if not isinstance(value, str) or not value.startswith("m") or not value[1:].isdigit():
        return None
    return int(value[1:])


def is_audio(message_type: str, mime: str | None) -> bool:
    return message_type in ("audio", "voice") or (mime or "").startswith("audio/")


@dataclass
class DayInfo:
    day: date
    message_ids: list[int] = field(default_factory=list)
    read_media: list[int] = field(default_factory=list)
    audio_count: int = 0
    waiting_since: datetime | None = None  # mídia ainda em leitura (mais recente)

    @property
    def message_count(self) -> int:
        return len(self.message_ids)

    @property
    def fingerprint(self) -> str:
        raw = ",".join(map(str, sorted(self.message_ids))) + "|"
        raw += ",".join(map(str, sorted(self.read_media)))
        return hashlib.sha256(raw.encode()).hexdigest()

    def ready(self, now: datetime) -> bool:
        wait = timedelta(hours=get_settings().DAILY_LOG_MEDIA_WAIT_HOURS)
        return self.waiting_since is None or self.waiting_since + wait <= now


def overview(session: Session, contact_id: int) -> dict[date, DayInfo]:
    """Visão leve (sem decifrar texto) de todos os dias com mensagens do contato."""
    rows = session.execute(
        select(
            Message.id,
            Message.sent_at,
            Message.type,
            Media.id,
            Media.status,
            Media.mime_type,
            Media.extracted_text.is_not(None),
            Media.created_at,
        )
        .outerjoin(Media, Media.message_id == Message.id)
        .where(Message.contact_id == contact_id, Message.deleted_at.is_(None))
        .order_by(Message.id)
    ).all()
    days: dict[date, DayInfo] = {}
    seen: set[int] = set()
    for msg_id, sent_at, mtype, media_id, status, mime, has_text, media_created in rows:
        info = days.setdefault(local_day(sent_at), DayInfo(local_day(sent_at)))
        if msg_id not in seen:
            seen.add(msg_id)
            info.message_ids.append(msg_id)
        if media_id is None:
            continue
        if has_text and status == MediaStatus.PROCESSED:
            info.read_media.append(media_id)
            info.audio_count += int(is_audio(mtype, mime))
        elif status in _IN_PROGRESS:
            since = [t for t in (info.waiting_since, media_created) if t is not None]
            info.waiting_since = max(since) if since else sent_at
    return days


@dataclass(frozen=True)
class Item:
    message_id: int
    sent_at: datetime
    author: str  # contato | escritorio
    source: str  # texto | audio | documento | midia
    text: str
    doc_type: str | None = None


@dataclass
class DayText:
    info: DayInfo
    items: list[Item]

    @property
    def day(self) -> date:
        return self.info.day

    @property
    def chars(self) -> int:
        return sum(len(i.text) for i in self.items)


def load_texts(session: Session, contact_id: int, days: list[DayInfo]) -> list[DayText]:
    """Decifra só as mensagens dos dias pedidos."""
    wanted = {i for d in days for i in d.message_ids}
    by_day = {d.day: d for d in days}
    if not wanted:
        return []
    messages = session.scalars(
        select(Message).where(Message.id.in_(wanted)).order_by(Message.sent_at, Message.id)
    ).all()
    media_rows: dict[int, list[Media]] = defaultdict(list)
    for media in session.scalars(
        select(Media).where(Media.message_id.in_(wanted)).order_by(Media.id)
    ).all():
        media_rows[media.message_id].append(media)
    out: dict[date, list[Item]] = defaultdict(list)
    for msg in messages:
        author = "escritorio" if msg.direction == MessageDirection.OUT else "contato"
        parts: list[str] = []
        source, doc_type = "texto", None
        if (msg.text or "").strip():
            parts.append(msg.text or "")
        for media in media_rows.get(msg.id, []):
            audio = is_audio(msg.type, media.mime_type)
            if media.caption and media.caption not in parts:
                parts.append(media.caption)
            if media.status == MediaStatus.PROCESSED and (media.extracted_text or "").strip():
                source = "audio" if audio else "documento"
                doc_type = None if audio else media.doc_description
                parts.append(media.extracted_text or "")
            else:
                source = "midia"
                parts.append(f"[{_KIND_PT.get(msg.type, 'arquivo')} sem leitura]")
        if not parts:
            continue
        text = mask_text("\n".join(p.strip() for p in parts if p.strip()))
        out[local_day(msg.sent_at)].append(
            Item(msg.id, msg.sent_at, author, source, text, doc_type)
        )
    return [DayText(by_day[d], out.get(d, [])) for d in sorted(by_day)]


def render_day(day: DayText) -> str:
    rows = []
    for item in day.items:
        attrs = (
            f'id="{ref(item.message_id)}" hora="{item.sent_at.astimezone(TZ):%H:%M}" '
            f'autor="{item.author}" fonte="{item.source}"'
        )
        if item.doc_type:
            attrs += f' tipo="{html.escape(item.doc_type)}"'
        rows.append(f"<m {attrs}>{html.escape(item.text, quote=False)}</m>")
    return f'<dia data="{fmt_day(day.day)}">\n' + "\n".join(rows) + "\n</dia>"


def plan_groups(days: list[DayText]) -> list[list[DayText]]:
    """Agrupa dias curtos e seguidos (D55). Dia grande vai sozinho."""
    s = get_settings()
    groups: list[list[DayText]] = []
    size = 0
    for day in sorted(days, key=lambda d: d.day):
        big = day.info.message_count > s.DAILY_LOG_SMART_THRESHOLD
        fits = (
            groups
            and not big
            and not is_smart(groups[-1])
            and len(groups[-1]) < s.DAILY_LOG_MAX_DAYS_PER_CALL
            and size + day.chars <= s.DAILY_LOG_CHUNK_MAX_CHARS
        )
        if fits:
            groups[-1].append(day)
            size += day.chars
        else:
            groups.append([day])
            size = day.chars
    return groups


def is_smart(group: list[DayText]) -> bool:
    return any(d.info.message_count > get_settings().DAILY_LOG_SMART_THRESHOLD for d in group)
