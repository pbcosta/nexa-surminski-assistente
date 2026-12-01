"""Configuração comum dos testes. Somente dados FICTÍCIOS."""

import os

import pytest
from cryptography.fernet import Fernet

# Chave efêmera, gerada a cada execução: nenhum segredo real é usado nos testes.
os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode()

from app.core import crypto
from app.core.config import get_settings


@pytest.fixture(autouse=True)
def _clear_caches():
    get_settings.cache_clear()
    crypto._fernet_for.cache_clear()
    crypto._hmac_key_for.cache_clear()
    yield
    get_settings.cache_clear()
