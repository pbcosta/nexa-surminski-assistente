"""Painel: importação de conversas exportadas (etapas 04 e 05b).

O upload recebe o arquivo bruto no corpo (não multipart, que gravaria o zip em
claro num arquivo temporário) e cifra bloco a bloco. Vários arquivos: a página
envia um por requisição. O compartilhamento do Android chega ao service worker,
que reenvia o arquivo para cá também em corpo bruto (D41).
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.panel_auth import NO_STORE, require_panel_user, require_same_origin
from app.core.config import get_settings
from app.core.db import get_session
from app.domain.models import (
    ChatImport,
    ChatImportStatus,
    Client,
    ClientKind,
    Contact,
    ContactClassification,
    UploadToken,
)
from app.services import upload_tokens
from app.services.case_files.service import INACTIVE_STATUSES
from app.services.chat_import import service
from app.services.chat_import.errors import ImportRefusedError, UploadTooLargeError
from app.services.chat_import.multipart import is_multipart
from app.services.chat_import.staging import StagingWriter
from app.services.chat_import.undo import can_undo, undo_deadline, undo_import

logger = logging.getLogger(__name__)
WEB = Path(__file__).resolve().parent.parent / "web"
templates = Jinja2Templates(directory=WEB / "templates")
templates.env.filters["data"] = service.local_time
templates.env.globals["codigo"] = service.contact_code

router = APIRouter(
    prefix="/painel",
    dependencies=[Depends(require_panel_user), Depends(require_same_origin)],
)
Db = Annotated[Session, Depends(get_session)]

STATUS_PT = {
    ChatImportStatus.AWAITING_CONFIRMATION: "Aguardando confirmação",
    ChatImportStatus.QUEUED: "Lido, na fila para importar",
    ChatImportStatus.DONE: "Importado",
    ChatImportStatus.FAILED: "Falhou",
    ChatImportStatus.CANCELLED: "Cancelada",
    ChatImportStatus.UNDONE: "Desfeita",
}
CLASS_PT = {
    "unknown": "sem classificação",
    "client": "cliente",
    "lead": "lead",
    "personal": "pessoal",
    "supplier_other": "fornecedor ou outro",
    "uncertain": "a revisar",
}
CHANNEL_PT = {"panel": "painel", "shortcut": "atalho do iPhone"}
ASSOCIATED_PT = {
    service.BY_PHONE: "associada pelo telefone",
    service.BY_ALIAS: "associada pela importação anterior",
    service.BY_LAWYER: "associada por você",
}
MAX_STATUS_IDS = 50


class PhoneIn(BaseModel):
    phone: str = Field(max_length=40)


class ConfirmIn(BaseModel):
    contact_id: int | None = None
    author_index: int
    classification: str | None = None


def _json(data: dict | list, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=NO_STORE)


def _refused(exc: ImportRefusedError, status: int = 422) -> JSONResponse:
    return _json({"erro": exc.message_pt}, status)


def _page(request: Request, name: str, **context) -> Response:
    return templates.TemplateResponse(request, name, context, headers=NO_STORE)


def stage_label(item: ChatImport) -> str:
    """Progresso: recebido → lido → aguardando confirmação → importado → processado."""
    if item.status == ChatImportStatus.DONE and item.processed_at is not None:
        return "Processado"
    return STATUS_PT[item.status]


def _expiring_tokens(session: Session, now: datetime) -> list[UploadToken]:
    rows = session.scalars(select(UploadToken).where(UploadToken.revoked_at.is_(None))).all()
    return [t for t in rows if upload_tokens.expiring_soon(t, now)]


@router.get("/arquivos/{name}")
def asset(name: str) -> Response:
    types = {
        "importar.js": "text/javascript",
        "contatos.js": "text/javascript",
        "aparelhos.js": "text/javascript",
        "painel.css": "text/css",
    }
    if name not in types:
        raise HTTPException(404, headers=NO_STORE)
    content = (WEB / "static" / name).read_bytes()
    return Response(content, media_type=types[name], headers=NO_STORE)


@router.get("/importar")
def list_imports(request: Request, session: Db, compartilhado: str | None = None) -> Response:
    now = datetime.now(UTC)
    items = session.scalars(select(ChatImport).order_by(ChatImport.id.desc()).limit(50)).all()
    s = get_settings()
    return _page(
        request,
        "importar.html",
        items=items,
        stage=stage_label,
        channel_pt=CHANNEL_PT,
        can_undo=lambda i: can_undo(i, now),
        undo_deadline=undo_deadline,
        shared=compartilhado,
        expiring=_expiring_tokens(session, now),
        max_zip_mb=s.IMPORT_MAX_ZIP_MB,
    )


@router.post("/importar")
async def upload(request: Request, session: Db) -> JSONResponse:
    if is_multipart(request.headers.get("content-type")):
        # Multipart gravaria o zip em claro em /tmp (D30). Quem recebe o
        # compartilhamento do Android é o service worker, que reenvia em corpo bruto.
        return _json({"erro": "Envie o arquivo .zip direto, sem formulário."}, 415)
    writer = await run_in_threadpool(StagingWriter)
    try:
        async for chunk in request.stream():
            await run_in_threadpool(writer.write, chunk)
        rel = await run_in_threadpool(writer.close)
    except UploadTooLargeError as exc:
        writer.abort()
        return _refused(exc, 413)
    except BaseException:
        writer.abort()  # inclui conexão interrompida
        raise
    try:
        item = await run_in_threadpool(service.create_import, session, rel)
    except ImportRefusedError as exc:
        logger.warning("importação: arquivo recusado", extra={"size_bytes": writer.size})
        return _refused(exc)
    return _json({"id": item.id, "etapa": stage_label(item)}, 201)


@router.post("/compartilhar")
def shared_without_worker() -> RedirectResponse:
    """O compartilhamento chegou sem o service worker (app não instalado ou navegador sem
    suporte). O corpo NÃO é lido: nada vai para /tmp. A página pede para enviar de novo."""
    return RedirectResponse(
        "/painel/importar?compartilhado=falhou", status_code=303, headers=NO_STORE
    )


@router.get("/importar/estado")
def import_status(session: Db, ids: Annotated[str, Query(max_length=600)] = "") -> JSONResponse:
    """Progresso de várias importações (a tela de upload consulta enquanto processa)."""
    try:
        wanted = [int(x) for x in ids.split(",") if x][:MAX_STATUS_IDS]
    except ValueError:
        raise HTTPException(422, headers=NO_STORE) from None
    rows = session.scalars(select(ChatImport).where(ChatImport.id.in_(wanted))).all()
    out = []
    for item in rows:
        entry = {"id": item.id, "etapa": stage_label(item), "status": item.status.value}
        if item.status == ChatImportStatus.DONE:
            entry["resumo"] = service.summary_pt(item)
        if item.status == ChatImportStatus.FAILED:
            entry["erro"] = "Não foi possível importar. Exporte de novo e envie outra vez."
        out.append(entry)
    return _json(out)


@router.get("/importar/{import_id}")
def detail(import_id: int, request: Request, session: Db) -> Response:
    item = session.get(ChatImport, import_id)
    if item is None:
        raise HTTPException(404, headers=NO_STORE)
    contact = session.get(Contact, item.contact_id) if item.contact_id else None
    now = datetime.now(UTC)
    return _page(
        request,
        "importacao.html",
        item=item,
        status=stage_label(item),
        waiting=item.status == ChatImportStatus.AWAITING_CONFIRMATION,
        cancellable=item.status
        in (ChatImportStatus.AWAITING_CONFIRMATION, ChatImportStatus.QUEUED),
        undoable=can_undo(item, now),
        deadline=undo_deadline(item),
        summary=service.summary_pt(item) if item.status == ChatImportStatus.DONE else None,
        associated=ASSOCIATED_PT.get(item.associated_by or ""),
        channel=CHANNEL_PT.get(item.channel, item.channel),
        authors=json.loads(item.authors or "[]"),
        suggestions=service.suggestions(session, item),
        contact=contact,
        class_pt=CLASS_PT,
    )


@router.post("/importar/{import_id}/telefone")
def set_phone(import_id: int, data: PhoneIn, session: Db) -> JSONResponse:
    try:
        service.set_phone(session, import_id, data.phone)
    except ImportRefusedError as exc:
        return _refused(exc)
    return _json({"ok": True})


@router.post("/importar/{import_id}/confirmar")
def confirm(import_id: int, data: ConfirmIn, session: Db) -> JSONResponse:
    try:
        service.confirm(session, import_id, data.contact_id, data.author_index, data.classification)
    except ImportRefusedError as exc:
        return _refused(exc)
    return _json({"ok": True})


@router.post("/importar/{import_id}/cancelar")
def cancel(import_id: int, session: Db) -> JSONResponse:
    try:
        service.cancel(session, import_id)
    except ImportRefusedError as exc:
        return _refused(exc)
    return _json({"ok": True})


@router.post("/importar/{import_id}/desfazer")
def undo(import_id: int, session: Db) -> JSONResponse:
    try:
        removed = undo_import(session, import_id, service.LAWYER)
    except ImportRefusedError as exc:
        return _refused(exc)
    return _json({"ok": True, "removidas": removed})


@router.get("/desatualizadas")
def stale(request: Request, session: Db) -> Response:
    """Clientes e leads ativos sem importação há mais de EXPORT_STALE_DAYS."""
    days = get_settings().EXPORT_STALE_DAYS
    cutoff = datetime.now(UTC) - timedelta(days=days)
    contacts = session.scalars(
        select(Contact)
        .where(
            Contact.classification.in_((ContactClassification.CLIENT, ContactClassification.LEAD)),
            Contact.excluded.is_(False),
            Contact.content_purged_at.is_(None),
            or_(Contact.last_import_at.is_(None), Contact.last_import_at < cutoff),
            # Só casos ativos: fora ex-cliente e status de encerramento dado pela advogada.
            ~exists().where(
                Client.contact_id == Contact.id,
                or_(
                    Client.kind == ClientKind.FORMER_CLIENT,
                    Client.status.in_(INACTIVE_STATUSES),
                ),
            ),
        )
        .order_by(Contact.last_import_at.asc().nulls_first(), Contact.id)
    ).all()
    return _page(request, "desatualizadas.html", contacts=contacts, days=days, class_pt=CLASS_PT)
