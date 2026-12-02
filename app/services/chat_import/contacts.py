"""Associação da conversa ao contato.

Só o TELEFONE associa sozinho, e só quando aponta para um único contato. O nome,
mesmo idêntico e único, apenas sugere: homônimos não podem juntar conversas de
clientes diferentes. A advogada confirma na tela.
"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import hmac_digest
from app.domain.models import Contact
from app.services.chat_import.parser import normalize_text
from app.services.media.policy import is_blocked

MAX_SUGGESTIONS = 20
_PHONE = re.compile(r"^\+?[\d\s().\-]{10,25}$")


def phone_variants(value: str | None) -> list[str]:
    """Formas do telefone (só dígitos): com 55 e com/sem o nono dígito. Vazio se não é telefone."""
    raw = re.sub("[‐-―]", "-", (value or "").strip())
    if not _PHONE.match(raw):
        return []
    digits = re.sub(r"\D", "", raw)
    if not 10 <= len(digits) <= 15:
        return []
    if not raw.startswith("+") and len(digits) in (10, 11):
        digits = "55" + digits
    out = [digits]
    if digits.startswith("55"):
        area, local = digits[2:4], digits[4:]
        if len(local) == 9 and local.startswith("9"):
            out.append(f"55{area}{local[1:]}")
        elif len(local) == 8 and local[0] in "6789":  # fixo não ganha nono dígito
            out.append(f"55{area}9{local}")
    return out


def contacts_by_phone(session: Session, value: str | None) -> list[Contact]:
    hashes = [hmac_digest(v) for v in phone_variants(value)]
    if not hashes:
        return []
    return list(
        session.scalars(
            select(Contact).where(Contact.wa_id_hash.in_(hashes)).order_by(Contact.id)
        ).all()
    )


def suggestions_by_name(session: Session, names: list[str]) -> list[Contact]:
    """Contatos com nome igual ou parecido (nunca associa sozinho). Bloqueados não aparecem."""
    wanted = [n for n in (normalize_text(v) for v in names) if len(n) >= 3]
    exact: list[Contact] = []
    similar: list[Contact] = []
    for contact in session.scalars(select(Contact).order_by(Contact.id)):
        if is_blocked(contact):
            continue
        known = [n for n in map(normalize_text, (contact.saved_name, contact.profile_name)) if n]
        if any(n in wanted for n in known):
            exact.append(contact)
        elif any(len(n) >= 3 and (n in w or w in n) for n in known for w in wanted):
            similar.append(contact)
    return (exact + similar)[:MAX_SUGGESTIONS]
