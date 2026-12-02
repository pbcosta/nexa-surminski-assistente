"""Trilha de decisões, sem conteúdo, nome ou telefone."""

from sqlalchemy.orm import Session

from app.domain.models import AuditLog

SYSTEM = "sistema"


def record(session: Session, action: str, contact_id: int | None, actor: str) -> None:
    session.add(AuditLog(action=action, contact_id=contact_id, actor=actor[:64]))
