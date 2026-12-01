"""Webhooks do WhatsApp (Cloud API, coexistência). Somente RECEBIMENTO.

- GET  /webhooks/whatsapp: verificação da assinatura do webhook (hub.challenge).
- POST /webhooks/whatsapp: valida a origem conforme o provedor, grava o evento
  bruto cifrado (idempotente) e responde 200 rápido. Todo o processamento fica
  no worker (`app.worker.jobs`).

Não existe, e não deve existir, nenhuma rota de envio de mensagens.
"""

import hmac
import json
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.db import get_session
from app.services.whatsapp.ingest import store_raw_event
from app.services.whatsapp.provider import ProviderNotConfiguredError, get_provider

router = APIRouter(prefix="/webhooks")
logger = logging.getLogger(__name__)


@router.get("/whatsapp")
def verify_subscription(
    mode: Annotated[str | None, Query(alias="hub.mode")] = None,
    verify_token: Annotated[str | None, Query(alias="hub.verify_token")] = None,
    challenge: Annotated[str | None, Query(alias="hub.challenge")] = None,
) -> PlainTextResponse:
    expected = get_settings().WHATSAPP_VERIFY_TOKEN.get_secret_value()
    ok = (
        mode == "subscribe"
        and bool(expected)
        and verify_token is not None
        and hmac.compare_digest(expected.encode("utf-8"), verify_token.encode("utf-8"))
        and challenge is not None
    )
    if not ok:
        logger.warning("webhook: verificação recusada")
        return PlainTextResponse("forbidden", status_code=403)
    logger.info("webhook: verificação aceita")
    return PlainTextResponse(challenge)


@router.post("/whatsapp")
async def receive(
    request: Request, session: Annotated[Session, Depends(get_session)]
) -> JSONResponse:
    try:
        provider = get_provider()
    except ProviderNotConfiguredError:
        logger.error("webhook: provedor sem adaptador", extra={"provider_name": "outro"})
        return JSONResponse({"status": "provider_not_configured"}, status_code=503)

    body = await request.body()
    if not provider.verify_webhook(request.headers, request.query_params, body):
        logger.warning("webhook: origem inválida", extra={"provider_name": provider.name})
        return JSONResponse({"status": "unauthorized"}, status_code=401)

    try:
        parsed = json.loads(body)
        if not isinstance(parsed, dict):
            raise ValueError
    except ValueError:
        logger.warning("webhook: corpo não é JSON", extra={"size_bytes": len(body)})
        return JSONResponse({"status": "bad_request"}, status_code=400)

    try:
        event_id, duplicate = await run_in_threadpool(store_raw_event, session, body, provider.name)
    except SQLAlchemyError as exc:
        # 500 faz a Meta reenviar depois; nada se perde.
        logger.error("webhook: falha ao gravar", extra={"error_type": type(exc).__name__})
        return JSONResponse({"status": "error"}, status_code=500)

    logger.info(
        "webhook: evento recebido",
        extra={
            "raw_event_id": event_id,
            "duplicate": duplicate,
            "provider_name": provider.name,
            "size_bytes": len(body),
        },
    )
    return JSONResponse({"status": "ok"})
