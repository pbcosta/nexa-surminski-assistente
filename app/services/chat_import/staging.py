"""Zip em espera, cifrado em blocos, em `MEDIA_DIR/imports/<uuid>.bin`.

O zip nunca fica em claro no disco: o upload é cifrado bloco a bloco e a leitura
decifra só o bloco pedido (`open_reader` devolve um arquivo com `seek`, que o
`zipfile` usa diretamente).
Formato: registros de 4 bytes (tamanho do token) + token Fernet.
"""

from __future__ import annotations

import io
import os
import uuid
from datetime import datetime
from pathlib import Path

from app.core.config import get_settings
from app.core.crypto import decrypt_bytes, encrypt_bytes
from app.services.chat_import.errors import ImportRefusedError, UploadTooLargeError

BLOCK = 4 * 1024 * 1024


def _root() -> Path:
    return Path(get_settings().MEDIA_DIR).resolve() / "imports"


def _full(rel: str) -> Path:
    full = (_root().parent / rel).resolve()
    if full.parent != _root():
        raise ImportRefusedError("Caminho de importação inválido.")
    return full


class StagingWriter:
    """Recebe pedaços de qualquer tamanho. Chame `close()` ou `abort()`."""

    def __init__(self) -> None:
        root = _root()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.rel = f"imports/{uuid.uuid4().hex}.bin"
        fd = os.open(_full(self.rel), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self._fh = os.fdopen(fd, "wb")
        self._buf = bytearray()
        self._limit = get_settings().IMPORT_MAX_ZIP_MB * 1024 * 1024
        self.size = 0

    def write(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > self._limit:
            raise UploadTooLargeError(
                f"Arquivo maior que o limite de {get_settings().IMPORT_MAX_ZIP_MB} MB."
            )
        self._buf += chunk
        while len(self._buf) >= BLOCK:
            self._flush(bytes(self._buf[:BLOCK]))
            del self._buf[:BLOCK]

    def _flush(self, block: bytes) -> None:
        token = encrypt_bytes(block)
        self._fh.write(len(token).to_bytes(4, "big") + token)

    def close(self) -> str:
        if self._buf:
            self._flush(bytes(self._buf))
            self._buf.clear()
        self._fh.flush()
        os.fsync(self._fh.fileno())
        self._fh.close()
        return self.rel

    def abort(self) -> None:
        self._fh.close()
        delete(self.rel)


class _Reader(io.RawIOBase):
    def __init__(self, path: Path) -> None:
        self._fh = path.open("rb")
        self._index: list[tuple[int, int]] = []  # (posição do token, tamanho)
        total = path.stat().st_size
        pos = 0
        while pos < total:
            self._fh.seek(pos)
            size = int.from_bytes(self._fh.read(4), "big")
            if size <= 0 or pos + 4 + size > total:
                self._fh.close()
                raise ImportRefusedError("Arquivo em espera corrompido.")
            self._index.append((pos + 4, size))
            pos += 4 + size
        self._cached: tuple[int, bytes] | None = None
        self._pos = 0
        last = len(self._block(len(self._index) - 1)) if self._index else 0
        self._size = max(len(self._index) - 1, 0) * BLOCK + last

    def _block(self, n: int) -> bytes:
        if self._cached is None or self._cached[0] != n:
            pos, size = self._index[n]
            self._fh.seek(pos)
            self._cached = (n, decrypt_bytes(self._fh.read(size)))
        return self._cached[1]

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self._size}[whence]
        if base + offset < 0:
            raise OSError("posição inválida")
        self._pos = base + offset
        return self._pos

    def readinto(self, buffer) -> int:
        if self._pos >= self._size:
            return 0
        n, off = divmod(self._pos, BLOCK)
        data = self._block(n)[off : off + len(buffer)]
        buffer[: len(data)] = data
        self._pos += len(data)
        return len(data)

    def close(self) -> None:
        self._fh.close()
        super().close()


def open_reader(rel: str) -> io.BufferedReader:
    return io.BufferedReader(_Reader(_full(rel)), buffer_size=64 * 1024)


def delete(rel: str | None) -> None:
    if rel:
        _full(rel).unlink(missing_ok=True)


def sweep_orphans(referenced: set[str], older_than: datetime) -> int:
    """Apaga arquivos sem registro no banco (ex.: queda durante o upload)."""
    removed = 0
    root = _root()
    if not root.is_dir():
        return 0
    for path in root.glob("*.bin"):
        if f"imports/{path.name}" in referenced:
            continue
        if path.stat().st_mtime < older_than.timestamp():
            path.unlink(missing_ok=True)
            removed += 1
    return removed
