"""Aplicação FastAPI.

Fase atual: somente leitura no WhatsApp. Não existe (e não deve existir)
nenhum endpoint de envio de mensagens.
"""

import logging

from fastapi import FastAPI

from app.api.contacts import router as contacts_router
from app.api.health import router as health_router
from app.api.imports import router as imports_router
from app.api.webhooks import router as webhooks_router
from app.core.config import get_settings
from app.core.logging import configure_logging

configure_logging(get_settings().LOG_LEVEL)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="Assistente Surminski",
    docs_url=None,  # painel privado: sem documentação pública da API
    redoc_url=None,
    openapi_url=None,
)
app.include_router(health_router)
app.include_router(webhooks_router)
app.include_router(imports_router)
app.include_router(contacts_router)
