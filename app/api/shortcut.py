"""Atalho do iPhone: envio de conversa exportada com token de envio (05b, D41).

`POST /api/importacoes/atalho` com `Authorization: Bearer <token>`. Aceita o arquivo
no corpo (opção "Arquivo" do Atalhos) ou multipart com o campo `file` (opção
"Formulário"), lido em streaming direto para o cifrador, sem arquivo temporário.

O token só envia: a resposta é um texto curto para a notificação do iPhone e não traz
nome, telefone nem conteúdo. Conversa nova fica aguardando confirmação no painel (sem
IA); com telefone ou alias conhecido, a importação roda na hora.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.panel_auth import NO_STORE
from app.core.db import get_session
from app.domain.models import ChatImport, ChatImportChannel, ChatImportStatus, UploadToken
from app.services import upload_tokens
from app.services.chat_import import service
from app.services.chat_import.errors import ImportRefusedError, UploadTooLargeError
from app.services.chat_import.multipart import FileExtractor, boundary_of, is_multipart
from app.services.chat_import.staging import StagingWriter

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/importacoes")
Db = Annotated[Session, Depends(get_session)]

RECEIVED_PT = "Recebido. Abra o painel para conferir."


def _text(message: str, status: int = 200, headers: dict | None = None) -> PlainTextResponse:
    return PlainTextResponse(message, status_code=status, headers={**NO_STORE, **(headers or {})})


def _unauthorized() -> PlainTextResponse:
    # Sem detalhe: ausente, desconhecido, revogado ou vencido respondem igual.
    return _text("Não autorizado.", 401, {"WWW-Authenticate": "Bearer"})


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else None


def _authenticate(session: Session, request: Request) -> UploadToken | None:
    return upload_tokens.verify(session, _bearer(request))


async def _receive(request: Request, writer: StagingWriter) -> None:
    content_type = request.headers.get("content-type", "")
    if is_multipart(content_type):
        extractor = FileExtractor(boundary_of(content_type), writer.write)
        async for chunk in request.stream():
            await run_in_threadpool(extractor.feed, chunk)
        extractor.close()
    else:
        async for chunk in request.stream():
            await run_in_threadpool(writer.write, chunk)


def _finish_sync(session: Session, token_id: int, import_id: int) -> str:
    """Marca o uso do token e, se o contato já é conhecido, importa na hora."""
    token = session.get(UploadToken, token_id)
    if token is not None:
        token.last_used_at = datetime.now(UTC)
        session.commit()
    item = session.get(ChatImport, import_id)
    if item is None or item.status != ChatImportStatus.QUEUED:
        return RECEIVED_PT
    try:
        service.process_one(session, import_id=import_id)
    except Exception as exc:  # o worker tenta de novo
        session.rollback()
        logger.warning(
            "atalho: importação ficou para o worker",
            extra={"chat_import_id": import_id, "error_type": type(exc).__name__},
        )
        return RECEIVED_PT
    session.expire_all()
    item = session.get(ChatImport, import_id)
    if item is None or item.status != ChatImportStatus.DONE or item.contact_id is None:
        return RECEIVED_PT
    return (
        f"Conversa associada a {service.contact_code(item.contact_id)}: {service.summary_pt(item)}."
    )


@router.post("/atalho")
async def upload(request: Request, session: Db) -> PlainTextResponse:
    token = await run_in_threadpool(_authenticate, session, request)
    if token is None:
        logger.warning("atalho: token recusado")
        return _unauthorized()
    token_id = token.id
    if not upload_tokens.limiter.allow(token_id):
        logger.warning("atalho: limite de envios", extra={"upload_token_id": token_id})
        return _text("Muitos envios em pouco tempo. Tente de novo mais tarde.", 429)

    writer = await run_in_threadpool(StagingWriter)
    try:
        await _receive(request, writer)
        rel = await run_in_threadpool(writer.close)
    except UploadTooLargeError as exc:
        writer.abort()
        return _text(exc.message_pt, 413)
    except ImportRefusedError as exc:
        writer.abort()
        return _text(exc.message_pt, 422)
    except BaseException:
        writer.abort()  # inclui conexão interrompida
        raise
    try:
        item = await run_in_threadpool(
            service.create_import, session, rel, ChatImportChannel.SHORTCUT, token_id
        )
    except ImportRefusedError as exc:
        logger.warning(
            "atalho: arquivo recusado",
            extra={"upload_token_id": token_id, "size_bytes": writer.size},
        )
        return _text(exc.message_pt, 422)
    message = await run_in_threadpool(_finish_sync, session, token_id, item.id)
    logger.info(
        "atalho: conversa recebida",
        extra={"upload_token_id": token_id, "chat_import_id": item.id},
    )
    return _text(message, 201)
