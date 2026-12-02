"""Arquivos de mídia cifrados em disco. Somente dados FICTÍCIOS."""

import stat
from datetime import UTC, datetime

import pytest

from app.services.media import storage


def test_grava_cifrado_e_le_de_volta(media_dir):
    conteudo = b"AUDIO FICTICIO de teste " * 50
    rel = storage.save_encrypted(conteudo, datetime(2026, 12, 1, tzinfo=UTC))
    assert rel.startswith("2026/12/") and rel.endswith(".bin")
    full = media_dir / rel
    bruto = full.read_bytes()
    assert b"AUDIO FICTICIO" not in bruto  # cifrado em repouso
    assert stat.S_IMODE(full.stat().st_mode) == 0o600
    assert storage.read_decrypted(rel) == conteudo
    assert not list(media_dir.rglob("*.tmp"))


def test_caminho_nao_revela_nome_nem_telefone(media_dir):
    rel = storage.save_encrypted(b"x")
    assert "5551" not in rel and len(rel.rsplit("/", 1)[1]) == len("0" * 32 + ".bin")


def test_apagar(media_dir):
    rel = storage.save_encrypted(b"x")
    assert storage.delete(rel) is True
    assert not (media_dir / rel).exists()
    assert storage.delete(rel) is False
    assert storage.delete(None) is False


def test_recusa_caminho_fora_do_diretorio(media_dir):
    with pytest.raises(storage.StoragePathError):
        storage.read_decrypted("../../etc/passwd")
    with pytest.raises(storage.StoragePathError):
        storage.delete("/etc/passwd")
