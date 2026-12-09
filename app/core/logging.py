"""Logging estruturado (JSON) sem dados pessoais.

O `PIIMaskingFilter` atua em duas camadas:
1. por nome de campo: qualquer `extra` cujo nome indique conteúdo ou dado pessoal
   (texto, CPF, e-mail, telefone, endereço, tokens...) é substituído por "[REDACTED]";
2. por padrão: CPF, e-mail, telefone, cabeçalho Bearer e tokens OAuth do Google
   são mascarados dentro de qualquer string (mensagem, argumentos e extras).

Regra do projeto: registre só IDs e metadados técnicos. O filtro é uma rede de
segurança, não uma licença para logar conteúdo.
"""

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

REDACTED = "[REDACTED]"

SENSITIVE_KEYS = frozenset(
    {
        "text", "body", "caption", "content", "message_text", "transcript", "transcription",
        "payload", "raw", "cpf", "email", "e_mail", "phone", "telefone", "wa_id", "from",
        "address", "endereco", "name", "nome", "profile_name",
        "token", "access_token", "refresh_token", "id_token", "secret", "client_secret",
        "app_secret", "password", "senha", "authorization", "api_key", "encryption_key",
    }
)  # fmt: skip

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Tokens primeiro, para não serem quebrados pelos padrões numéricos.
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [TOKEN]"),
    (re.compile(r"\bya29\.[A-Za-z0-9._-]+"), "[TOKEN]"),
    (re.compile(r"\b1//[A-Za-z0-9._-]+"), "[TOKEN]"),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{10,}"), "[TOKEN]"),
    (re.compile(r"\bEA[A-Za-z0-9]{20,}"), "[TOKEN]"),  # tokens de acesso da Meta
    (re.compile(r"\bsa_envio_[A-Za-z0-9_-]+"), "[TOKEN]"),  # token do atalho do iPhone
    # Parâmetros de URL com segredo (ex.: verificação do webhook, callback OAuth).
    (
        re.compile(
            r"(?i)\b(hub\.verify_token|verify_token|access_token|refresh_token|code|token)=[^&\s\"]+"
        ),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[EMAIL]"),
    (re.compile(r"(?<!\d)\d{3}[.\s]?\d{3}[.\s]?\d{3}[-./\s]?\d{2}(?!\d)"), "[CPF]"),
    (re.compile(r"(?<!\w)\+\d[\d\s().-]{8,18}\d(?!\w)"), "[TELEFONE]"),
    (
        re.compile(
            r"(?<!\w)(?:\+?55[\s.-]*)?\(?0?\d{2}\)?[\s.-]*(?:9[\s.-]?)?\d{4}[\s.-]*\d{4}(?!\w)"
        ),
        "[TELEFONE]",
    ),
    (  # celular sem DDD
        re.compile(r"(?<!\w)9[\s.-]?\d{4}[\s.-]?\d{4}(?!\w)"),
        "[TELEFONE]",
    ),
]

# Atributos padrão do LogRecord, que não são "extras".
_STD_ATTRS = frozenset(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {
    "message",
    "asctime",
    "taskName",
    "color_message",  # duplicata colorida do uvicorn
}


def mask_text(value: str) -> str:
    for pattern, replacement in _PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def _is_sensitive_key(key: str) -> bool:
    k = key.lower()
    return k in SENSITIVE_KEYS or k.endswith(("_token", "_secret", "_key", "_password"))


def _is_technical_id(key: str) -> bool:
    k = key.lower()
    return k == "id" or k.endswith("_id")


def mask_value(value: Any, key: str | None = None) -> Any:
    if key is not None and _is_sensitive_key(key):
        return REDACTED
    if isinstance(value, str):
        if key is not None and _is_technical_id(key):
            return value  # IDs técnicos (message_id, raw_event_id...) ficam legíveis
        return mask_text(value)
    if isinstance(value, dict):
        return {k: mask_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [mask_value(v) for v in value]
    return value


def _strip_query(path: Any) -> Any:
    return path.split("?", 1)[0] if isinstance(path, str) else path


class PIIMaskingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Log de acesso do uvicorn: args = (cliente, método, caminho, http, status).
        # A query string pode trazer segredos (ex.: ?token= da 360dialog): sai inteira.
        if (
            record.name == "uvicorn.access"
            and isinstance(record.args, tuple)
            and len(record.args) >= 3
        ):
            args = list(record.args)
            args[2] = _strip_query(args[2])
            record.args = tuple(args)
        # Resolve a mensagem final e a mascara (args podem trazer conteúdo).
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = mask_text(message)
        record.args = None
        for key, value in list(vars(record).items()):
            if key not in _STD_ATTRS:
                setattr(record, key, mask_value(value, key))
        if record.exc_info and record.exc_info[1] is not None:
            # Exceções podem conter conteúdo na mensagem; guardamos só o texto mascarado.
            record.exc_text = mask_text(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STD_ATTRS:
                data[key] = value
        if record.exc_text:
            data["exc"] = record.exc_text
        return json.dumps(data, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(PIIMaskingFilter())
    handler.setFormatter(JSONFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "apscheduler"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
