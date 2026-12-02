"""Painel: importação de conversas exportadas (etapa 04).

O upload recebe o arquivo bruto no corpo (não multipart, que gravaria o zip em
claro num arquivo temporário) e cifra bloco a bloco.
"""

import json
import logging
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.panel_auth import NO_STORE, require_panel_user, require_same_origin
from app.core.db import get_session
from app.domain.models import ChatImport, ChatImportStatus, Contact
from app.services.chat_import import service
from app.services.chat_import.errors import ImportRefusedError, UploadTooLargeError
from app.services.chat_import.staging import StagingWriter

logger = logging.getLogger(__name__)
WEB = Path(__file__).resolve().parent.parent / "web"
templates = Jinja2Templates(directory=WEB / "templates")
TZ = ZoneInfo("America/Sao_Paulo")
templates.env.filters["data"] = lambda d: d.astimezone(TZ).strftime("%d/%m/%Y %H:%M")

router = APIRouter(
    prefix="/painel",
    dependencies=[Depends(require_panel_user), Depends(require_same_origin)],
)
Db = Annotated[Session, Depends(get_session)]

STATUS_PT = {
    ChatImportStatus.AWAITING_CONFIRMATION: "Aguardando confirmação",
    ChatImportStatus.QUEUED: "Na fila",
    ChatImportStatus.DONE: "Concluída",
    ChatImportStatus.FAILED: "Falhou",
    ChatImportStatus.CANCELLED: "Cancelada",
}
CLASS_PT = {
    "unknown": "sem classificação",
    "client": "cliente",
    "lead": "lead",
    "personal": "pessoal",
    "supplier_other": "fornecedor ou outro",
    "uncertain": "a revisar",
}


class PhoneIn(BaseModel):
    phone: str = Field(max_length=40)


class ConfirmIn(BaseModel):
    contact_id: int | None = None
    author_index: int
    classification: str | None = None


def _json(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=NO_STORE)


def _refused(exc: ImportRefusedError, status: int = 422) -> JSONResponse:
    return _json({"erro": exc.message_pt}, status)


def _page(request: Request, name: str, **context) -> Response:
    return templates.TemplateResponse(request, name, context, headers=NO_STORE)


@router.get("/arquivos/{name}")
def asset(name: str) -> Response:
    types = {
        "importar.js": "text/javascript",
        "contatos.js": "text/javascript",
        "painel.css": "text/css",
    }
    if name not in types:
        raise HTTPException(404, headers=NO_STORE)
    content = (WEB / "static" / name).read_bytes()
    return Response(content, media_type=types[name], headers=NO_STORE)


@router.get("/importar")
def list_imports(request: Request, session: Db) -> Response:
    items = session.scalars(select(ChatImport).order_by(ChatImport.id.desc()).limit(50)).all()
    return _page(request, "importar.html", items=items, status_pt=STATUS_PT)


@router.post("/importar")
async def upload(request: Request, session: Db) -> JSONResponse:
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
    return _json({"id": item.id}, 201)


@router.get("/importar/{import_id}")
def detail(import_id: int, request: Request, session: Db) -> Response:
    item = session.get(ChatImport, import_id)
    if item is None:
        raise HTTPException(404, headers=NO_STORE)
    contact = session.get(Contact, item.contact_id) if item.contact_id else None
    return _page(
        request,
        "importacao.html",
        item=item,
        status=STATUS_PT[item.status],
        waiting=item.status == ChatImportStatus.AWAITING_CONFIRMATION,
        cancellable=item.status
        in (ChatImportStatus.AWAITING_CONFIRMATION, ChatImportStatus.QUEUED),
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
