import pytest
from cryptography.fernet import Fernet

from app.core import crypto
from app.core.crypto import (
    DecryptionError,
    EncryptedText,
    decrypt_bytes,
    decrypt_text,
    encrypt_bytes,
    encrypt_text,
    hmac_digest,
)

TEXTO = "Olá, aqui é a Cliente Fictícia — CPF 000.000.000-00"


def test_texto_ida_e_volta():
    token = encrypt_text(TEXTO)
    assert TEXTO not in token
    assert decrypt_text(token) == TEXTO


def test_cifra_nao_deterministica():
    assert encrypt_text(TEXTO) != encrypt_text(TEXTO)


def test_bytes_ida_e_volta():
    data = b"\x00\x01audio-ficticio\xff"
    assert decrypt_bytes(encrypt_bytes(data)) == data


def test_chave_errada_gera_erro_sem_conteudo(monkeypatch):
    token = encrypt_text(TEXTO)
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    crypto.get_settings.cache_clear()
    with pytest.raises(DecryptionError) as exc:
        decrypt_text(token)
    assert TEXTO not in str(exc.value)


def test_dado_corrompido_gera_erro():
    with pytest.raises(DecryptionError):
        decrypt_text("isto-nao-e-um-token")


def test_rotacao_de_chave(monkeypatch):
    antiga = Fernet.generate_key().decode()
    nova = Fernet.generate_key().decode()
    monkeypatch.setenv("ENCRYPTION_KEY", antiga)
    crypto.get_settings.cache_clear()
    token_antigo = encrypt_text(TEXTO)

    monkeypatch.setenv("ENCRYPTION_KEY", f"{nova},{antiga}")
    crypto.get_settings.cache_clear()
    assert decrypt_text(token_antigo) == TEXTO  # ainda lê o antigo
    token_novo = encrypt_text(TEXTO)

    monkeypatch.setenv("ENCRYPTION_KEY", nova)
    crypto.get_settings.cache_clear()
    assert decrypt_text(token_novo) == TEXTO  # o novo usa a chave nova


def test_chave_vazia_falha(monkeypatch):
    monkeypatch.setenv("ENCRYPTION_KEY", " , ")
    crypto.get_settings.cache_clear()
    with pytest.raises(ValueError):
        encrypt_text("x")


def test_hmac_deterministico_e_sem_valor_em_claro():
    a = hmac_digest("5551900000000")
    assert a == hmac_digest("5551900000000")
    assert a != hmac_digest("5551900000001")
    assert len(a) == 64 and "5551900000000" not in a


def test_hmac_depende_da_chave(monkeypatch):
    a = hmac_digest("valor")
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    crypto.get_settings.cache_clear()
    assert hmac_digest("valor") != a


def test_tipo_encrypted_text():
    t = EncryptedText()
    stored = t.process_bind_param(TEXTO, None)
    assert stored is not None and TEXTO not in stored
    assert t.process_result_value(stored, None) == TEXTO
    assert t.process_bind_param(None, None) is None
    assert t.process_result_value(None, None) is None
