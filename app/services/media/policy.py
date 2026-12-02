"""Regras de quem pode ter mídia processada (decisão D20, 2026-12-01).

- Cliente ou lead: a mídia é transcrita/lida.
- Pessoal ou na lista de exclusão: bloqueado; a mídia é apagada (arquivo e textos).
  Pessoal pela IA tem carência (`purge_after`): o conteúdo fica cifrado, intacto e
  fora de qualquer processamento até o prazo (etapa 05).
- Qualquer outra classe (unknown, uncertain, supplier_other):
  a mídia fica cifrada, aguardando a decisão.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ColumnElement, and_, or_

from app.domain.models import Contact, ContactClassification, Media, MediaStatus
from app.services.media import storage

PROCESSABLE = frozenset({ContactClassification.CLIENT, ContactClassification.LEAD})


def is_blocked(contact: Contact) -> bool:
    return contact.excluded or contact.classification == ContactClassification.PERSONAL


def is_purge_due(contact: Contact, now: datetime) -> bool:
    """Bloqueado e sem carência a cumprir: o conteúdo deve ser apagado."""
    if contact.excluded:
        return True
    return contact.classification == ContactClassification.PERSONAL and (
        contact.purge_after is None or contact.purge_after <= now
    )


def purge_due_sql(now: datetime) -> ColumnElement[bool]:
    return or_(
        Contact.excluded.is_(True),
        and_(
            Contact.classification == ContactClassification.PERSONAL,
            or_(Contact.purge_after.is_(None), Contact.purge_after <= now),
        ),
    )


def in_grace_sql(now: datetime) -> ColumnElement[bool]:
    return and_(
        Contact.excluded.is_(False),
        Contact.classification == ContactClassification.PERSONAL,
        Contact.purge_after.is_not(None),
        Contact.purge_after > now,
    )


def visible_contact() -> ColumnElement[bool]:
    """Filtro OBRIGATÓRIO de extração, resumo, busca e assistente (etapas 06 a 08)."""
    return and_(Contact.excluded.is_(False), Contact.classification.in_(PROCESSABLE))


def is_processable(contact: Contact) -> bool:
    return not is_blocked(contact) and contact.classification in PROCESSABLE


def purge_media_row(media: Media, now: datetime) -> str | None:
    """Limpa a linha (textos e caminho) de mídia de contato bloqueado.

    Devolve o caminho do arquivo, que o chamador apaga com `delete_files` DEPOIS
    do commit (se o commit falhar, o arquivo continua referenciado e é refeito).
    """
    path = media.storage_path
    media.storage_path = None
    media.extracted_text = None
    media.doc_description = None
    media.caption = None
    media.filename = None
    media.status = MediaStatus.PURGED
    media.purged_at = now
    media.next_attempt_at = None
    return path


def delete_files(paths: list[str | None]) -> int:
    """Apaga os arquivos já desvinculados no banco. Devolve quantos existiam."""
    return sum(1 for p in paths if storage.delete(p))
