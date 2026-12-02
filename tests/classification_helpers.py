"""Apoio aos testes de classificação (etapa 05). Somente dados FICTÍCIOS."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import text as sql

from app.core.crypto import DecryptionError, decrypt_bytes, decrypt_text, hmac_digest
from app.domain.models import Contact, ContactClassification, Message, MessageDirection
from app.domain.models import MessageOrigin as Origin
from tests.media_helpers import FakeAnthropic

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
LATER = datetime.now(UTC) + timedelta(hours=1)
WA = "5551911110000"
CONVERSAS = Path(__file__).parent / "fixtures" / "conversas"
_seq = iter(range(1, 10**6))


def verdict(classe="pessoal", confianca=0.95, motivo="assunto fictício") -> str:
    return json.dumps({"classe": classe, "confianca": confianca, "motivo_curto": motivo})


def fake(classe="pessoal", confianca=0.95, motivo="assunto fictício") -> FakeAnthropic:
    return FakeAnthropic(verdict(classe, confianca, motivo))


def add_contact(sf, wa=WA, lines=("in:um", "in:dois", "out:tres"), **kw) -> int:
    with sf() as s:
        c = Contact(wa_id=wa, wa_id_hash=hmac_digest(wa), phone=wa, **kw)
        s.add(c)
        s.commit()
        cid = c.id
    add_lines(sf, cid, *lines)
    return cid


def add_lines(sf, cid, *lines, created_at=None, mtype="text") -> None:
    with sf() as s:
        for line in lines:
            who, _, body = line.partition(":")
            n = next(_seq)
            s.add(
                Message(
                    wamid=f"wamid.CLS.{n}",
                    contact_id=cid,
                    direction=MessageDirection(who),
                    origin=Origin.API,
                    type=mtype,
                    text=body or None,
                    sent_at=NOW + timedelta(seconds=n),
                    created_at=created_at or NOW,
                )
            )
        s.commit()


def contact(sf, cid) -> Contact:
    with sf() as s:
        return s.get(Contact, cid)


def count(sf, table: str) -> int:
    with sf() as s:
        return s.execute(sql(f"SELECT count(*) FROM {table}")).scalar()  # noqa: S608


def set_cls(sf, cid, cls: ContactClassification, **kw) -> None:
    with sf() as s:
        c = s.get(Contact, cid)
        c.classification = cls
        for k, v in kw.items():
            setattr(c, k, v)
        s.commit()


def dump_everything(engine, media_dir) -> str:
    """Todas as colunas de todas as tabelas e todos os arquivos, decifrados."""
    out = []
    with engine.connect() as conn:
        tables = conn.execute(
            sql("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
        for table in list(tables):
            for row in conn.execute(sql(f'SELECT * FROM "{table}"')):  # noqa: S608
                for value in row:
                    if isinstance(value, str) and value.startswith("gAAAA"):
                        value = decrypt_text(value)
                    out.append(f"{table}: {value}")
    for path in media_dir.rglob("*"):
        if path.is_file():
            raw = path.read_bytes()
            try:
                out.append(decrypt_bytes(raw).decode("utf-8", "replace"))
            except DecryptionError:
                out.append(raw.decode("utf-8", "replace"))
    return "\n".join(out)
