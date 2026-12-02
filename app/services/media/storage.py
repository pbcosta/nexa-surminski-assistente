"""Arquivos de mídia cifrados em disco.

- Conteúdo cifrado com Fernet (`app.core.crypto.encrypt_bytes`). O maior arquivo
  do WhatsApp tem 100 MB; o acréscimo de ~1,4× do Fernet é aceitável (D22).
- Caminho sem nome, telefone ou nome original: `AAAA/MM/<uuid>.bin`, relativo a
  `MEDIA_DIR`. O caminho relativo fica cifrado em `Media.storage_path`.
- Escrita atômica (arquivo temporário + rename) e permissão 0600.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import get_settings
from app.core.crypto import decrypt_bytes, encrypt_bytes


class StoragePathError(ValueError):
    """Caminho fora de MEDIA_DIR (nunca deveria acontecer)."""


def _root() -> Path:
    return Path(get_settings().MEDIA_DIR).resolve()


def _resolve(rel_path: str) -> Path:
    root = _root()
    full = (root / rel_path).resolve()
    if not full.is_relative_to(root):
        raise StoragePathError("caminho de mídia fora do diretório configurado")
    return full


def save_encrypted(data: bytes, now: datetime | None = None) -> str:
    """Cifra e grava. Devolve o caminho relativo a MEDIA_DIR."""
    now = now or datetime.now(UTC)
    rel = f"{now:%Y}/{now:%m}/{uuid.uuid4().hex}.bin"
    full = _resolve(rel)
    full.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = full.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(encrypt_bytes(data))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, full)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return rel


def read_decrypted(rel_path: str) -> bytes:
    return decrypt_bytes(_resolve(rel_path).read_bytes())


def delete(rel_path: str | None) -> bool:
    """Apaga o arquivo. Devolve True se existia. Caminho vazio é ignorado."""
    if not rel_path:
        return False
    full = _resolve(rel_path)
    existed = full.exists()
    full.unlink(missing_ok=True)
    return existed
