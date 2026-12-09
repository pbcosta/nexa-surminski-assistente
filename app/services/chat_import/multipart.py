"""Leitura de multipart/form-data em streaming, sem arquivo temporário (05b, D41).

Exceção à D30, só na rota do atalho do iPhone: o app Atalhos pode mandar o arquivo
como "Formulário". O corpo é lido aos pedaços e os bytes da parte `file` vão direto
para o `sink` (o cifrador em blocos). Nada passa por `/tmp` nem fica inteiro na memória.
As outras partes são descartadas (com limite de tamanho).
"""

from __future__ import annotations

import re
from collections.abc import Callable

from app.services.chat_import.errors import ImportRefusedError

FIELD = "file"
MAX_HEADER_BYTES = 8 * 1024
MAX_OTHER_PART_BYTES = 64 * 1024
_BOUNDARY = re.compile(r'boundary=(?:"([^"]{1,70})"|([^\s;,"]{1,70}))', re.IGNORECASE)
_NAME = re.compile(r'(?:^|;)\s*name="([^"]*)"', re.IGNORECASE)

_MALFORMED = "O envio do atalho veio num formato não reconhecido."


def is_multipart(content_type: str | None) -> bool:
    return (content_type or "").split(";", 1)[0].strip().lower() == "multipart/form-data"


def boundary_of(content_type: str) -> bytes:
    m = _BOUNDARY.search(content_type)
    if not m:
        raise ImportRefusedError(_MALFORMED)
    return (m.group(1) or m.group(2)).encode("latin-1")


class FileExtractor:
    """Alimente com `feed(pedaço)` e termine com `close()`."""

    def __init__(self, boundary: bytes, sink: Callable[[bytes], None]) -> None:
        self._delim = b"--" + boundary
        self._marker = b"\r\n" + self._delim
        self._sink = sink
        self._buf = bytearray()
        self._state = "preamble"
        self._current_is_file = False
        self._other_bytes = 0
        self.found = False

    def feed(self, chunk: bytes) -> None:
        self._buf += chunk
        while self._step():
            pass
        if self._state == "headers" and len(self._buf) > MAX_HEADER_BYTES:
            raise ImportRefusedError(_MALFORMED)
        if self._state == "preamble" and len(self._buf) > MAX_HEADER_BYTES:
            raise ImportRefusedError(_MALFORMED)

    def _step(self) -> bool:
        if self._state == "preamble":
            # O corpo começa no delimitador (o preâmbulo, se houver, é ignorado).
            if self._buf.startswith(self._delim):
                del self._buf[: len(self._delim)]
                self._state = "after_delim"
                return True
            idx = self._buf.find(self._marker)
            if idx < 0:
                return False
            del self._buf[: idx + len(self._marker)]
            self._state = "after_delim"
            return True
        if self._state == "after_delim":
            if len(self._buf) < 2:
                return False
            if self._buf[:2] == b"--":
                self._state = "done"
                self._buf.clear()
                return False
            if self._buf[:2] != b"\r\n":
                raise ImportRefusedError(_MALFORMED)
            del self._buf[:2]
            self._state = "headers"
            return True
        if self._state == "headers":
            idx = self._buf.find(b"\r\n\r\n")
            if idx < 0:
                return False
            headers = bytes(self._buf[:idx]).decode("utf-8", "replace")
            del self._buf[: idx + 4]
            self._start_part(headers)
            self._state = "data"
            return True
        if self._state == "data":
            idx = self._buf.find(self._marker)
            if idx >= 0:
                self._emit(bytes(self._buf[:idx]))
                del self._buf[: idx + len(self._marker)]
                self._state = "after_delim"
                return True
            keep = len(self._marker) - 1
            if len(self._buf) > keep:
                self._emit(bytes(self._buf[:-keep]))
                del self._buf[:-keep]
            return False
        if self._state == "done":
            self._buf.clear()  # epílogo ignorado
        return False

    def _start_part(self, headers: str) -> None:
        name = None
        for line in headers.split("\r\n"):
            key, _, value = line.partition(":")
            if key.strip().lower() == "content-disposition":
                m = _NAME.search(value)
                name = m.group(1) if m else None
        self._current_is_file = name == FIELD
        if self._current_is_file:
            if self.found:
                raise ImportRefusedError("Envie uma conversa por vez.")
            self.found = True
        self._other_bytes = 0

    def _emit(self, data: bytes) -> None:
        if not data:
            return
        if self._current_is_file:
            self._sink(data)
            return
        self._other_bytes += len(data)
        if self._other_bytes > MAX_OTHER_PART_BYTES:
            raise ImportRefusedError(_MALFORMED)

    def close(self) -> None:
        if self._state != "done" or not self.found:
            raise ImportRefusedError(
                'Não encontrei o arquivo no envio. No atalho, use o campo "file".'
            )
