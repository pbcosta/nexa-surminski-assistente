"""E-mail de alerta técnico para a NEXA (etapa 07).

Só texto fixo e números: nunca nome, telefone, conteúdo de conversa ou nome de
arquivo. Sem `SMTP_HOST` ou `ALERT_EMAIL_TO`, não envia (o alerta fica no painel e no
log). Conexão sempre cifrada (STARTTLS ou SSL). Falha de envio não derruba o worker.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.core.config import get_settings

logger = logging.getLogger(__name__)
TIMEOUT_SECONDS = 20


def is_configured() -> bool:
    s = get_settings()
    return bool(s.SMTP_HOST and s.ALERT_EMAIL_TO)


def send_alert(subject: str, body: str) -> bool:
    """Envia o alerta. True se o servidor aceitou."""
    s = get_settings()
    if not is_configured():
        logger.warning("alerta por e-mail não enviado: SMTP não configurado")
        return False
    msg = EmailMessage()
    msg["Subject"] = f"[Assistente Surminski] {subject}"
    msg["From"] = s.SMTP_FROM or s.SMTP_USER or s.ALERT_EMAIL_TO
    msg["To"] = s.ALERT_EMAIL_TO
    msg.set_content(body)
    context = ssl.create_default_context()
    try:
        if s.SMTP_SECURITY == "ssl":
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                s.SMTP_HOST, s.SMTP_PORT, timeout=TIMEOUT_SECONDS, context=context
            )
        else:
            server = smtplib.SMTP(s.SMTP_HOST, s.SMTP_PORT, timeout=TIMEOUT_SECONDS)
        with server:
            if s.SMTP_SECURITY == "starttls":
                server.starttls(context=context)
            if s.SMTP_USER:
                server.login(s.SMTP_USER, s.SMTP_PASSWORD.get_secret_value())
            server.send_message(msg)
    except (OSError, smtplib.SMTPException) as exc:
        logger.error("alerta por e-mail falhou", extra={"error_type": type(exc).__name__})
        return False
    logger.info("alerta por e-mail enviado")
    return True
