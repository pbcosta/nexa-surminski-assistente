"""Lembrar a associação de uma conversa exportada a um contato (D43).

Só o HMAC do título normalizado é guardado: o nome no arquivo (Android, `kind=title`)
e o autor das mensagens do contato (`kind=author`, vale para Android e iOS).

A associação automática exige as três coisas:
1. os aliases encontrados apontam para um único contato;
2. um único autor do arquivo casa com um alias de autor desse contato;
3. ao menos uma mensagem do arquivo já está gravada para o contato (D31).
Contato que mudou de nome no celular não casa e volta a pedir confirmação.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.crypto import hmac_digest
from app.domain.models import ChatAlias
from app.services.chat_import.contacts import phone_variants
from app.services.chat_import.parser import normalize_text

TITLE = "title"
AUTHOR = "author"


def alias_key(value: str | None) -> str | None:
    norm = normalize_text(value)
    if not norm:
        return None
    return hmac_digest(f"chat_alias|{norm}")


def remember(
    session: Session, contact_id: int, title: str | None, contact_author: str, actor: str
) -> None:
    """Grava os aliases desta conversa (idempotente). Telefone não vira alias (D29 cobre)."""
    for kind, value in ((TITLE, title), (AUTHOR, contact_author)):
        key = alias_key(value)
        if key is None or phone_variants(value):
            continue
        session.execute(
            insert(ChatAlias)
            .values(contact_id=contact_id, alias_hash=key, kind=kind, confirmed_by=actor)
            .on_conflict_do_nothing(constraint="uq_chat_aliases_contact_hash")
        )


@dataclass(frozen=True)
class AliasMatch:
    contact_id: int
    author: str


def resolve(session: Session, title: str | None, authors: list[str]) -> AliasMatch | None:
    keys_by_author = {alias_key(a): a for a in authors}
    keys_by_author.pop(None, None)
    title_key = alias_key(title)
    keys = set(keys_by_author) | ({title_key} if title_key else set())
    if not keys:
        return None
    rows = session.scalars(select(ChatAlias).where(ChatAlias.alias_hash.in_(keys))).all()
    found = [
        r
        for r in rows
        if (r.kind == TITLE and r.alias_hash == title_key)
        or (r.kind == AUTHOR and r.alias_hash in keys_by_author)
    ]
    contacts = {r.contact_id for r in found}
    if len(contacts) != 1:
        return None  # nenhum ou mais de um contato com o mesmo nome
    matched_authors = {keys_by_author[r.alias_hash] for r in found if r.kind == AUTHOR}
    if len(matched_authors) != 1:
        return None
    return AliasMatch(contacts.pop(), matched_authors.pop())
