"""Exports FICTÍCIOS do WhatsApp (Android e iOS), gerados em memória."""

from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from app.core.crypto import hmac_digest
from app.domain.models import (
    Contact,
    ContactClassification,
    Media,
    Message,
    MessageDirection,
    MessageOrigin,
)
from app.services.chat_import.staging import StagingWriter

WA = "5551911110000"
FONE = "+55 51 91111-0000"
DRA = "Dra. Exemplo"
AUDIO = b"OggS audio ficticio"

ANDROID = (
    "10/03/2026 09:00 - As mensagens e ligações são protegidas com a criptografia de ponta "
    "a ponta.\n"
    f"10/03/2026 09:01 - {FONE}: Bom dia\n"
    "segunda linha\n"
    f"10/03/2026 09:02 - {DRA}: ok\n"
    f"10/03/2026 09:02 - {DRA}: ok\n"
    f"10/03/2026 09:03 - {FONE}: \u200ePTT-20260310-WA0001.opus (arquivo anexado)\n"
    f"10/03/2026 09:04 - {FONE}: <Mídia oculta>\n"
    f"10/03/2026 09:05 - {FONE}: Mensagem apagada\n"
    f"10/03/2026 09:06 - {DRA}: combinado <Mensagem editada>\n"
)
IOS = (
    f"\ufeff[10/03/2026, 09:00:00] {FONE}: \u200eAs mensagens e ligações são protegidas com a "
    "criptografia de ponta a ponta.\r\n"
    f"[10/03/2026, 09:01:10] {FONE}: Bom dia\r\nsegunda linha\r\n"
    f"[10/03/2026, 09:02:05] {DRA}: ok\r\n"
    f"\u200e[10/03/2026, 09:03:07] {FONE}: \u200e<anexado: 00000004-AUDIO-2026.opus>\r\n"
    f"[10/03/2026, 09:04:00] {FONE}: \u200eimagem ocultada\r\n"
    f"[10/03/2026, 09:05:00] {FONE}: \u200eMensagem apagada\r\n"
    f"[10/03/2026, 09:06:00] {DRA}: combinado \u200e<Mensagem editada>\r\n"
)


def make_zip(files: dict[str, bytes | str], method=ZIP_DEFLATED) -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w", method) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def android_zip(text: str = ANDROID, name: str = FONE, media: bool = True) -> bytes:
    files: dict[str, bytes | str] = {f"Conversa do WhatsApp com {name}.txt": text}
    if media:
        files["PTT-20260310-WA0001.opus"] = AUDIO
    return make_zip(files)


def ios_zip(text: str = IOS) -> bytes:
    return make_zip({"_chat.txt": text, "00000004-AUDIO-2026.opus": AUDIO})


def stage(data: bytes) -> str:
    w = StagingWriter()
    w.write(data)
    return w.close()


def add_contact(
    session_factory,
    wa: str = WA,
    saved_name: str | None = None,
    classification=ContactClassification.CLIENT,
    excluded: bool = False,
) -> int:
    with session_factory() as s:
        c = Contact(
            wa_id=wa,
            wa_id_hash=hmac_digest(wa),
            phone=wa,
            saved_name=saved_name,
            classification=classification,
            excluded=excluded,
        )
        s.add(c)
        s.commit()
        return c.id


def utc(hour: int, minute: int, second: int = 0) -> datetime:
    """10/03/2026, hora de Brasília → UTC (-03:00)."""
    return datetime(2026, 3, 10, hour + 3, minute, second, tzinfo=UTC)


def add_message(session_factory, contact_id, at, text=None, out=False, mtype="text", **kw) -> int:
    media = kw.pop("media", None)
    with session_factory() as s:
        m = Message(
            wamid=kw.pop("wamid", f"wamid.F{at.timestamp()}{out}{mtype}"),
            contact_id=contact_id,
            direction=MessageDirection.OUT if out else MessageDirection.IN,
            origin=MessageOrigin.HISTORY,
            type=mtype,
            text=text,
            sent_at=at,
            **kw,
        )
        s.add(m)
        if media is not None:
            s.add(Media(message=m, **media))
        s.commit()
        return m.id


# ---------------------------------------------------------------- conversas longas (05b)

ANA = "Ana Exemplo"  # nome fictício salvo na agenda
BASE = datetime(2026, 3, 10, 8, 0, tzinfo=UTC)  # 05:00 em Brasília


def lines(n: int, start: int = 0, author: str = ANA, step_minutes: int = 3) -> list[tuple]:
    """Mensagens fictícias: (minuto, autor, texto). Contato fala nos pares."""
    out = []
    for i in range(start, start + n):
        who = author if i % 2 == 0 else DRA
        out.append((i * step_minutes, who, f"mensagem ficticia numero {i}"))
    return out


def _local(minutes: int):
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    return (BASE + timedelta(minutes=minutes)).astimezone(ZoneInfo("America/Sao_Paulo"))


def android_text(msgs: list[tuple]) -> str:
    return "".join(f"{_local(m):%d/%m/%Y %H:%M} - {who}: {text}\n" for m, who, text in msgs)


def ios_text(msgs: list[tuple]) -> str:
    return "".join(
        f"[{_local(m):%d/%m/%Y, %H:%M}:{7 + m % 40:02d}] {who}: {text}\r\n" for m, who, text in msgs
    )


def android_named_zip(msgs: list[tuple], name: str = ANA, files: dict | None = None) -> bytes:
    return make_zip({f"Conversa do WhatsApp com {name}.txt": android_text(msgs), **(files or {})})


def ios_named_zip(msgs: list[tuple], files: dict | None = None) -> bytes:
    return make_zip({"_chat.txt": ios_text(msgs), **(files or {})})
