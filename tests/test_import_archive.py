import io
import os
import stat
import struct
import warnings
from datetime import UTC, datetime, timedelta
from zipfile import ZipFile, ZipInfo

import pytest

from app.core.config import get_settings
from app.services.chat_import import archive, staging
from app.services.chat_import.archive import ChatArchive
from app.services.chat_import.errors import ImportRefusedError, UploadTooLargeError
from tests.export_helpers import ANDROID, AUDIO, android_zip, ios_zip, make_zip, stage


def open_zip(data: bytes) -> ChatArchive:
    return ChatArchive(io.BytesIO(data))


def test_leitura_e_titulo():
    with open_zip(android_zip(name="Ana Exemplo")) as a:
        assert a.title == "Ana Exemplo"
        assert a.read_chat() == ANDROID
        assert a.read_media("PTT-20260310-WA0001.opus") == AUDIO
    with open_zip(ios_zip()) as a:
        assert a.title is None


def test_anexo_txt_nao_confunde():
    with open_zip(make_zip({"_chat.txt": "x", "notas.txt": "y"})) as a:
        assert a.chat_name == "_chat.txt"


@pytest.mark.parametrize(
    "nome", ["../fora.jpg", "/etc/x.jpg", "a/../../b.jpg", "a\\b.jpg", "C:/x.jpg"]
)
def test_caminho_malicioso(nome):
    with pytest.raises(ImportRefusedError, match="caminho"):
        open_zip(make_zip({"_chat.txt": "x", nome: b"1"}))


def test_link_simbolico():
    info = ZipInfo("link.jpg")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    buf = io.BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("_chat.txt", "x")
        z.writestr(info, "/etc/passwd")
    with pytest.raises(ImportRefusedError, match="atalho"):
        open_zip(buf.getvalue())


def test_bomba_de_descompactacao():
    with pytest.raises(ImportRefusedError, match="suspeita"):
        open_zip(make_zip({"_chat.txt": "x", "a.jpg": b"\0" * 5_000_000}))


def test_limites(monkeypatch):
    monkeypatch.setattr(archive, "MAX_ENTRIES", 1)
    with pytest.raises(ImportRefusedError, match="demais"):
        open_zip(make_zip({"_chat.txt": "x", "a.jpg": b"1"}))
    monkeypatch.setattr(archive, "MAX_ENTRIES", 10)
    monkeypatch.setattr(archive, "MAX_ENTRY_BYTES", 10)
    with pytest.raises(ImportRefusedError, match="100 MB"):
        open_zip(make_zip({"_chat.txt": "x", "a.jpg": os.urandom(20)}))


def test_total_descompactado(monkeypatch):
    monkeypatch.setenv("IMPORT_MAX_UNZIPPED_MB", "1")
    get_settings.cache_clear()
    with pytest.raises(ImportRefusedError, match="grande demais"):
        open_zip(make_zip({"_chat.txt": "x", "a.jpg": os.urandom(1_100_000)}))


def test_tamanho_mentido_no_cabecalho():
    data = bytearray(make_zip({"_chat.txt": "x" * 5000}))
    # Diretório central: tamanho descompactado em +24. Diz 10, são 5000.
    pos = data.rfind(b"PK\x01\x02")
    data[pos + 24 : pos + 28] = struct.pack("<I", 10)
    with open_zip(bytes(data)) as a, pytest.raises(ImportRefusedError, match="corrompido"):
        a.read_chat()


def test_senha_duplicado_corrompido_e_sem_chat():
    data = bytearray(make_zip({"_chat.txt": "x"}))
    pos = data.rfind(b"PK\x01\x02")
    data[pos + 8] |= 1
    with pytest.raises(ImportRefusedError, match="senha"):
        open_zip(bytes(data))
    with pytest.raises(ImportRefusedError, match="mesmo nome"):
        open_zip(make_zip({"_chat.txt": "x", "a/1.jpg": b"1", "b/1.jpg": b"2"}))
    with pytest.raises(ImportRefusedError, match="válido"):
        open_zip(b"isto nao e zip")
    with pytest.raises(ImportRefusedError, match="Não encontrei"):
        open_zip(make_zip({"a.jpg": b"1"}))
    with (
        pytest.raises(ImportRefusedError, match="UTF-8"),
        open_zip(make_zip({"_chat.txt": b"\xff\xfe\xff"})) as a,
    ):
        a.read_chat()


def test_nome_duplicado_exato():
    buf = io.BytesIO()
    with warnings.catch_warnings(), ZipFile(buf, "w") as z:
        warnings.simplefilter("ignore")
        z.writestr("_chat.txt", "x")
        z.writestr("_chat.txt", "y")
    with pytest.raises(ImportRefusedError, match="mesmo nome"):
        open_zip(buf.getvalue())


# ---------------------------------------------------------------- arquivo em espera


def test_staging_cifrado_e_com_seek(media_dir, monkeypatch):
    monkeypatch.setattr(staging, "BLOCK", 1000)
    data = os.urandom(2500) + b"CONTEUDO-EM-CLARO" + os.urandom(1000)
    w = staging.StagingWriter()
    for i in range(0, len(data), 333):
        w.write(data[i : i + 333])
    rel = w.close()
    full = media_dir / rel
    assert b"CONTEUDO-EM-CLARO" not in full.read_bytes()
    assert full.stat().st_mode & 0o777 == 0o600
    with staging.open_reader(rel) as fh:
        assert fh.read() == data
        fh.seek(2490)
        assert fh.read(50) == data[2490:2540]
        fh.seek(-10, io.SEEK_END)
        assert fh.read() == data[-10:]
    staging.delete(rel)
    assert not full.exists()


def test_zip_lido_do_staging(media_dir, monkeypatch):
    monkeypatch.setattr(staging, "BLOCK", 100)
    with ChatArchive(staging.open_reader(stage(android_zip()))) as a:
        assert a.read_media("PTT-20260310-WA0001.opus") == AUDIO


def test_limite_de_upload(media_dir, monkeypatch):
    monkeypatch.setenv("IMPORT_MAX_ZIP_MB", "1")
    get_settings.cache_clear()
    w = staging.StagingWriter()
    with pytest.raises(UploadTooLargeError):
        for _ in range(3):
            w.write(b"x" * 500_000)
    w.abort()
    assert list((media_dir / "imports").iterdir()) == []


def test_caminho_de_staging_fora(media_dir):
    with pytest.raises(ImportRefusedError):
        staging.open_reader("../segredo.bin")


def test_orfaos(media_dir):
    keep, orphan = stage(b"a"), stage(b"b")
    future = datetime.now(UTC) + timedelta(hours=1)
    assert staging.sweep_orphans({keep}, future) == 1
    assert (media_dir / keep).exists() and not (media_dir / orphan).exists()
    assert staging.sweep_orphans(set(), datetime.now(UTC) - timedelta(hours=24)) == 0
