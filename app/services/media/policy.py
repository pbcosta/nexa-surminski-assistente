"""Regras de quem pode ter mídia processada (decisão D20, 2026-12-01).

- Cliente ou lead: a mídia é transcrita/lida.
- Pessoal ou na lista de exclusão: a mídia é apagada (arquivo e textos).
- Qualquer outra classe (unknown e, a partir da etapa 05, incerto/outros):
  a mídia fica cifrada, aguardando a decisão.
"""

from __future__ import annotations

from datetime import datetime

from app.domain.models import Contact, ContactClassification, Media, MediaStatus
from app.services.media import storage

PROCESSABLE = frozenset({ContactClassification.CLIENT, ContactClassification.LEAD})


def is_blocked(contact: Contact) -> bool:
    return contact.excluded or contact.classification == ContactClassification.PERSONAL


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
