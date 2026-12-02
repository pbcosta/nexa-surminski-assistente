"""Painel: revisão de contatos, carência e lista de exclusão (etapa 05).

Nenhum botão apaga com um clique: "pessoal", "excluir" e "apagar agora" abrem a tela de
confirmação, e o servidor recusa o pedido sem os dados mostrados nela.
"""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.imports import CLASS_PT, templates
from app.api.panel_auth import NO_STORE, require_panel_user, require_same_origin
from app.core.config import get_settings
from app.core.db import get_session
from app.domain.models import Contact, ContactClassification
from app.services.classification import decisions
from app.services.classification.decisions import DecisionRefusedError

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/painel/contatos",
    dependencies=[Depends(require_panel_user), Depends(require_same_origin)],
)
Db = Annotated[Session, Depends(get_session)]
User = Annotated[str, Depends(require_panel_user)]
CLS = ContactClassification
PAGE_LIMIT = 500

ACTION_PT = {
    "personal": "Marcar como pessoal e apagar",
    "exclude": "Pôr na lista de exclusão e apagar",
    "purge_now": "Apagar agora",
}
Action = Literal["personal", "exclude", "purge_now"]


class ClassIn(BaseModel):
    classe: str = Field(max_length=32)


class PhoneIn(BaseModel):
    phone: str = Field(max_length=40)


class RemovalIn(BaseModel):
    """Dados mostrados na tela de confirmação. Todos obrigatórios."""

    acao: Action
    ciente: Literal[True]
    total: int = Field(ge=0)
    last_message_id: int = Field(ge=0)
    palavra: str | None = Field(default=None, max_length=20)


def _ok(**data) -> JSONResponse:
    return JSONResponse({"ok": True, **data}, headers=NO_STORE)


def _refused(exc: DecisionRefusedError) -> JSONResponse:
    return JSONResponse({"erro": exc.message_pt}, status_code=exc.status, headers=NO_STORE)


@router.get("")
def review(request: Request, session: Db, user: User, desfeito: bool = False) -> Response:
    rows = session.scalars(
        select(Contact)
        .where(Contact.excluded.is_(False), Contact.content_purged_at.is_(None))
        .order_by(Contact.id.desc())
    ).all()
    doomed = [c for c in rows if c.classification == CLS.PERSONAL]
    doomed.sort(key=lambda c: (c.purge_after is not None, c.purge_after or c.created_at))
    to_review = [c for c in rows if c.classification == CLS.UNCERTAIN]
    others = [c for c in rows if c.classification not in (CLS.PERSONAL, CLS.UNCERTAIN)]
    blocked = session.scalars(
        select(Contact)
        .where(or_(Contact.excluded.is_(True), Contact.content_purged_at.is_not(None)))
        .order_by(Contact.id.desc())
        .limit(PAGE_LIMIT)
    ).all()
    return templates.TemplateResponse(
        request,
        "contatos.html",
        {
            "doomed": [(c, decisions.summarize(session, c)) for c in doomed],
            "to_review": [(c, decisions.summarize(session, c)) for c in to_review[:PAGE_LIMIT]],
            "others": others[:PAGE_LIMIT],
            "blocked": blocked,
            "class_pt": CLASS_PT,
            "undone": desfeito,
            "grace_hours": get_settings().PERSONAL_PURGE_GRACE_HOURS,
        },
        headers=NO_STORE,
    )


@router.get("/{contact_id}/apagar")
def removal_page(
    contact_id: int, acao: Action, request: Request, session: Db, user: User
) -> Response:
    contact = session.get(Contact, contact_id)
    if contact is None or not decisions.can_apply(contact, acao):
        raise HTTPException(404, headers=NO_STORE)
    return templates.TemplateResponse(
        request,
        "apagar_contato.html",
        {
            "s": decisions.summarize(session, contact),
            "acao": acao,
            "titulo": ACTION_PT[acao],
            "classe": CLASS_PT[contact.classification.value],
            "palavra": decisions.CONFIRM_WORD,
        },
        headers=NO_STORE,
    )


@router.post("/{contact_id}/apagar")
def remove(contact_id: int, data: RemovalIn, session: Db, user: User) -> JSONResponse:
    try:
        decisions.confirm_removal(
            session,
            contact_id,
            data.acao,
            data.total,
            data.last_message_id,
            data.palavra,
            user,
        )
    except DecisionRefusedError as exc:
        return _refused(exc)
    logger.info("painel: exclusão confirmada", extra={"contact_id": contact_id})
    return _ok()


@router.post("/{contact_id}/classe")
def change_class(contact_id: int, data: ClassIn, session: Db, user: User) -> JSONResponse:
    try:
        decisions.change_class(session, contact_id, data.classe, user)
    except DecisionRefusedError as exc:
        return _refused(exc)
    return _ok()


@router.post("/{contact_id}/desfazer")
def undo(contact_id: int, session: Db, user: User) -> JSONResponse:
    try:
        decisions.undo(session, contact_id, user)
    except DecisionRefusedError as exc:
        return _refused(exc)
    return _ok()


@router.post("/exclusao/incluir")
def exclude_phone(data: PhoneIn, session: Db, user: User) -> JSONResponse:
    try:
        contact_id = decisions.exclude_phone(session, data.phone, user)
    except DecisionRefusedError as exc:
        return _refused(exc)
    return _ok(contact_id=contact_id)


@router.post("/exclusao/remover")
def remove_phone(data: PhoneIn, session: Db, user: User) -> JSONResponse:
    try:
        decisions.remove_from_list(session, data.phone, user)
    except DecisionRefusedError as exc:
        return _refused(exc)
    return _ok()
