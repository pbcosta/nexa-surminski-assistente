"""Criptografia simétrica de campos sensíveis em repouso.

- Fernet (AES-128-CBC + HMAC-SHA256) via `MultiFernet`, o que permite rotação:
  `ENCRYPTION_KEY="nova,antiga"` cifra com a nova e ainda decifra com a antiga.
- `hmac_digest` gera um índice cego (blind index) determinístico para buscas e
  idempotência sem guardar o valor em claro. Usa uma subchave derivada (HKDF) da
  chave principal, separada da chave de cifra.
"""

import base64
import hashlib
import hmac
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from app.core.config import get_settings

__all__ = [
    "DecryptionError",
    "EncryptedText",
    "decrypt_bytes",
    "decrypt_text",
    "encrypt_bytes",
    "encrypt_text",
    "generate_key",
    "hmac_digest",
]


class DecryptionError(Exception):
    """Falha ao decifrar (chave errada ou dado corrompido). Não carrega o conteúdo."""


def generate_key() -> str:
    return Fernet.generate_key().decode()


def _parse_keys(raw: str) -> list[bytes]:
    keys = [k.strip().encode() for k in raw.split(",") if k.strip()]
    if not keys:
        raise ValueError("ENCRYPTION_KEY vazia")
    return keys


@lru_cache
def _fernet_for(raw: str) -> MultiFernet:
    return MultiFernet([Fernet(k) for k in _parse_keys(raw)])


@lru_cache
def _hmac_key_for(raw: str) -> bytes:
    primary = base64.urlsafe_b64decode(_parse_keys(raw)[0])
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"surminski/blind-index/v1"
    ).derive(primary)


def _raw_key() -> str:
    return get_settings().ENCRYPTION_KEY.get_secret_value()


def encrypt_bytes(data: bytes) -> bytes:
    return _fernet_for(_raw_key()).encrypt(data)


def decrypt_bytes(token: bytes) -> bytes:
    try:
        return _fernet_for(_raw_key()).decrypt(token)
    except InvalidToken as exc:
        raise DecryptionError("não foi possível decifrar o dado") from exc


def encrypt_text(value: str) -> str:
    return encrypt_bytes(value.encode("utf-8")).decode("ascii")


def decrypt_text(token: str) -> str:
    return decrypt_bytes(token.encode("ascii")).decode("utf-8")


def hmac_digest(value: str | bytes) -> str:
    """HMAC-SHA256 hexadecimal com subchave derivada. Determinístico."""
    data = value.encode("utf-8") if isinstance(value, str) else value
    return hmac.new(_hmac_key_for(_raw_key()), data, hashlib.sha256).hexdigest()


class EncryptedText(TypeDecorator[str]):
    """Coluna de texto cifrada de forma transparente (Fernet)."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect) -> str | None:
        return None if value is None else encrypt_text(value)

    def process_result_value(self, value: str | None, dialect) -> str | None:
        return None if value is None else decrypt_text(value)
