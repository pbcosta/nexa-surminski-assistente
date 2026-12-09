"""Aplicação FastAPI.

Fase atual: somente leitura no WhatsApp. Não existe (e não deve existir)
nenhum endpoint de envio de mensagens.

Modo exportação (D40): a entrada das conversas é só o .zip exportado pela
advogada. O webhook da WhatsApp Cloud API só é registrado com
`WHATSAPP_CLOUD_ENABLED=true`; desligado, `/webhooks/whatsapp` responde 404.
"""

import logging

from fastapi import FastAPI

from app.api.contacts import router as contacts_router
from app.api.devices import router as devices_router
from app.api.health import router as health_router
from app.api.imports import router as imports_router
from app.api.pwa import router as pwa_router
from app.api.shortcut import router as shortcut_router
from app.core.config import get_settings
from app.core.logging import configure_logging

configure_logging(get_settings().LOG_LEVEL)
logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Assistente Surminski",
        docs_url=None,  # painel privado: sem documentação pública da API
        redoc_url=None,
        openapi_url=None,
    )
    app.include_router(health_router)
    if settings.WHATSAPP_CLOUD_ENABLED:
        from app.api.webhooks import router as webhooks_router

        app.include_router(webhooks_router)
    app.include_router(pwa_router)
    app.include_router(imports_router)
    app.include_router(devices_router)
    app.include_router(contacts_router)
    app.include_router(shortcut_router)
    state = "enabled" if settings.WHATSAPP_CLOUD_ENABLED else "disabled"
    logger.info(f"api iniciada: whatsapp_cloud={state}", extra={"whatsapp_cloud": state})
    return app


app = create_app()
