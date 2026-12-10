"""Desfazer uma importação concluída (05b, D45).

Remove só as mensagens que aquela importação criou (`Message.chat_import_id`) e o que
foi derivado delas: mídia, arquivo cifrado, transcrição e leitura. Não desfaz:
- mídia que a importação só completou numa mensagem que já existia;
- a classificação do contato e o alias (decisão da advogada; mudam na tela própria);
- o custo de IA já gasto (o `usage_logs` fica, sem vínculo com a mídia apagada).
Fica registrado na trilha (ação, contato, quem, quando), sem conteúdo.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.models import ChatImport, ChatImportStatus, Contact, Media, Message
from app.services.case_files.records import undo_case_files
from app.services.chat_import.errors import ImportRefusedError
from app.services.classification import audit
from app.services.media.policy import delete_files
from app.services.registration.records import undo_registration
from app.services.whatsapp.ingest import lock_contact_messages

logger = logging.getLogger(__name__)

# Etapas 06 a 09: dados derivados das mensagens removidas (trechos indexados, registro
# diário...). Recebem os IDs das mensagens e devolvem arquivos a apagar após o commit.
UndoHook = Callable[[Session, int, list[int]], list[str | None]]
UNDO_HOOKS: list[UndoHook] = [undo_registration, undo_case_files]


def undo_deadline(item: ChatImport) -> datetime | None:
    if item.status != ChatImportStatus.DONE or item.finished_at is None:
        return None
    return item.finished_at + timedelta(days=get_settings().IMPORT_UNDO_DAYS)


def can_undo(item: ChatImport, now: datetime) -> bool:
    deadline = undo_deadline(item)
    return deadline is not None and now <= deadline


def _refresh_coverage(session: Session, contact: Contact) -> None:
    last_import, covered = session.execute(
        select(func.max(ChatImport.finished_at), func.max(ChatImport.last_at)).where(
            ChatImport.contact_id == contact.id, ChatImport.status == ChatImportStatus.DONE
        )
    ).one()
    contact.last_import_at = last_import
    contact.covered_until = covered


def undo_import(session: Session, import_id: int, actor: str, now: datetime | None = None) -> int:
    """Desfaz e devolve quantas mensagens saíram."""
    now = now or datetime.now(UTC)
    item = session.get(ChatImport, import_id, with_for_update=True)
    if item is None or not can_undo(item, now):
        raise ImportRefusedError("Esta importação não pode mais ser desfeita.")
    contact_id = item.contact_id
    paths: list[str | None] = []
    removed = 0
    if contact_id is not None:
        lock_contact_messages(session, contact_id)  # espera importações em curso
        ids = list(
            session.scalars(select(Message.id).where(Message.chat_import_id == import_id)).all()
        )
        for hook in UNDO_HOOKS:
            paths += hook(session, contact_id, ids)
        rows = session.scalars(
            select(Media).where(Media.message_id.in_(ids)).with_for_update()
        ).all()
        paths += [m.storage_path for m in rows]
        session.execute(delete(Media).where(Media.message_id.in_(ids)))
        session.execute(delete(Message).where(Message.id.in_(ids)))
        removed = len(ids)
    item.status = ChatImportStatus.UNDONE
    item.undone_at = now
    if contact_id is not None:
        contact = session.get(Contact, contact_id, with_for_update=True)
        if contact is not None:
            session.flush()
            _refresh_coverage(session, contact)
            contact.pipeline_requested_at = now  # dados derivados se refazem sem elas
    audit.record(session, "import_undone", contact_id, actor)
    session.commit()
    delete_files(paths)
    logger.info(
        "importação: desfeita",
        extra={"chat_import_id": import_id, "contact_id": contact_id, "n_removed": removed},
    )
    return removed
