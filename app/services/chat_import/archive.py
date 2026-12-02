"""Leitura segura do zip exportado.

Nada é extraído pelo nome do zip: as entradas são lidas em memória, uma a uma, e
gravadas (cifradas) com nome gerado por nós. Os limites valem antes e durante a
leitura, para não confiar só no que o cabeçalho declara.
"""

from __future__ import annotations

import stat
import zipfile
import zlib
from pathlib import PurePosixPath
from typing import BinaryIO

from app.core.config import get_settings
from app.services.chat_import.errors import ImportRefusedError

MAX_ENTRIES = 20_000
MAX_ENTRY_BYTES = 100 * 1024 * 1024
MAX_TXT_BYTES = 50 * 1024 * 1024
MAX_RATIO = 100
RATIO_MIN_BYTES = 1024 * 1024
_CHUNK = 1024 * 1024
_CHAT_PREFIXES = ("conversa do whatsapp com ", "whatsapp chat with ")


class ChatArchive:
    """Use como gerenciador de contexto. Fecha o arquivo de origem ao sair."""

    def __init__(self, fileobj: BinaryIO) -> None:
        self._fileobj = fileobj
        try:
            self._zip = zipfile.ZipFile(fileobj)
            self._entries = self._validate()
            self.chat_name = self._find_chat()
        except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError) as exc:
            fileobj.close()
            if isinstance(exc, ImportRefusedError):
                raise
            raise ImportRefusedError("O arquivo não é um zip válido.") from None
        except BaseException:
            fileobj.close()
            raise

    def __enter__(self) -> ChatArchive:
        return self

    def __exit__(self, *_exc) -> None:
        self._zip.close()
        self._fileobj.close()

    def _validate(self) -> dict[str, zipfile.ZipInfo]:
        infos = self._zip.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ImportRefusedError("O zip tem arquivos demais.")
        total = 0
        entries: dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            # `orig_filename` preserva o que o zipfile normalizaria.
            raw = info.orig_filename
            path = PurePosixPath(raw)
            if (
                not raw
                or "\\" in raw
                or "\x00" in raw
                or path.is_absolute()
                or ".." in path.parts
                or ":" in path.parts[0]
            ):
                raise ImportRefusedError("O zip tem um caminho de arquivo inválido.")
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ImportRefusedError("O zip tem um atalho (link), o que não é permitido.")
            if info.flag_bits & 0x1:
                raise ImportRefusedError("O zip tem senha. Exporte a conversa sem senha.")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ImportRefusedError("O zip usa uma compressão não aceita.")
            total += info.file_size
            if info.file_size > MAX_ENTRY_BYTES:
                raise ImportRefusedError("O zip tem um arquivo maior que 100 MB.")
            if info.file_size > RATIO_MIN_BYTES and info.file_size > MAX_RATIO * max(
                info.compress_size, 1
            ):
                raise ImportRefusedError("O zip tem uma compressão suspeita.")
            if info.is_dir() or path.parts[0] == "__MACOSX":
                continue
            if path.name in entries:
                raise ImportRefusedError("O zip tem arquivos com o mesmo nome.")
            entries[path.name] = info
        if total > get_settings().IMPORT_MAX_UNZIPPED_MB * 1024 * 1024:
            raise ImportRefusedError("O conteúdo do zip é grande demais.")
        return entries

    def _find_chat(self) -> str:
        texts = [n for n in self._entries if n.lower().endswith(".txt")]
        # A cliente pode ter enviado um .txt como anexo: o nome padrão tem prioridade.
        named = [n for n in texts if n == "_chat.txt"] or [
            n for n in texts if n.lower().startswith(_CHAT_PREFIXES)
        ]
        found = named or texts
        if len(found) != 1:
            raise ImportRefusedError("Não encontrei no zip o arquivo de texto da conversa.")
        if self._entries[found[0]].file_size > MAX_TXT_BYTES:
            raise ImportRefusedError("O texto da conversa é grande demais.")
        return found[0]

    @property
    def title(self) -> str | None:
        """Nome do contato no nome do arquivo (Android). iOS usa `_chat.txt`."""
        stem = self.chat_name[:-4]
        for prefix in _CHAT_PREFIXES:
            if stem.lower().startswith(prefix):
                return stem[len(prefix) :].strip() or None
        return None

    @property
    def names(self) -> set[str]:
        return set(self._entries) - {self.chat_name}

    def _read(self, name: str, limit: int) -> bytes:
        out = bytearray()
        try:
            with self._zip.open(self._entries[name]) as fh:
                while chunk := fh.read(_CHUNK):
                    out += chunk
                    if len(out) > limit:
                        raise ImportRefusedError("O zip tem um arquivo maior que o permitido.")
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError):
            raise ImportRefusedError("O zip está corrompido.") from None
        return bytes(out)

    def read_chat(self) -> str:
        try:
            return self._read(self.chat_name, MAX_TXT_BYTES).decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ImportRefusedError("O texto da conversa não está em UTF-8.") from None

    def read_media(self, name: str) -> bytes:
        return self._read(name, MAX_ENTRY_BYTES)
