"""Painel: Configurações → Aparelhos (tokens de envio do atalho do iPhone, D41).

O token aparece uma única vez, na resposta da criação. Depois só o nome do aparelho,
as datas e a situação ficam visíveis.
"""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.imports import templates
from app.api.panel_auth import NO_STORE, require_panel_user, require_same_origin
from app.core.config import get_settings
from app.core.db import get_session
from app.domain.models import UploadToken
from app.services import upload_tokens

router = APIRouter(
    prefix="/painel/aparelhos",
    dependencies=[Depends(require_panel_user), Depends(require_same_origin)],
)
Db = Annotated[Session, Depends(get_session)]


class DeviceIn(BaseModel):
    nome: str = Field(min_length=1, max_length=upload_tokens.MAX_DEVICE_NAME)


def _state(row: UploadToken, now: datetime) -> str:
    if row.revoked_at is not None:
        return "Revogado"
    if row.expires_at <= now:
        return "Vencido"
    if upload_tokens.expiring_soon(row, now):
        return "Vence em breve: crie um novo"
    return "Ativo"


@router.get("")
def list_devices(request: Request, session: Db) -> Response:
    now = datetime.now(UTC)
    rows = session.scalars(select(UploadToken).order_by(UploadToken.id.desc())).all()
    return templates.TemplateResponse(
        request,
        "aparelhos.html",
        {
            "rows": rows,
            "state": lambda r: _state(r, now),
            "active": lambda r: upload_tokens.is_active(r, now),
            "days": get_settings().UPLOAD_TOKEN_DAYS,
            "url": f"https://{get_settings().DOMAIN}/api/importacoes/atalho",
        },
        headers=NO_STORE,
    )


@router.post("")
def create_device(data: DeviceIn, session: Db) -> JSONResponse:
    try:
        row, raw = upload_tokens.create(session, data.nome)
    except ValueError as exc:
        return JSONResponse({"erro": str(exc)}, status_code=422, headers=NO_STORE)
    # Única vez em que o token sai do servidor.
    return JSONResponse({"id": row.id, "token": raw}, status_code=201, headers=NO_STORE)


@router.post("/{token_id}/revogar")
def revoke_device(token_id: int, session: Db) -> JSONResponse:
    if not upload_tokens.revoke(session, token_id):
        return JSONResponse({"erro": "Aparelho não encontrado."}, status_code=404, headers=NO_STORE)
    return JSONResponse({"ok": True}, headers=NO_STORE)
