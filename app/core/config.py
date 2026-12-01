"""Configuração central do sistema.

Todas as variáveis vêm do ambiente (ou do arquivo `.env`). Segredos usam
`SecretStr` para não vazarem em `repr`, tracebacks ou logs. Os nomes dos
modelos de IA ficam somente aqui.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
    )

    # Banco e segurança
    DATABASE_URL: str = "postgresql+psycopg://surminski:surminski@localhost:5432/surminski"
    # Uma ou mais chaves Fernet separadas por vírgula. A primeira cifra; todas decifram.
    ENCRYPTION_KEY: SecretStr
    MEDIA_DIR: str = "/data/media"
    DOMAIN: str = "localhost"

    # WhatsApp Cloud API (coexistência) — somente leitura
    WHATSAPP_APP_SECRET: SecretStr = SecretStr("")
    WHATSAPP_VERIFY_TOKEN: SecretStr = SecretStr("")
    WHATSAPP_ACCESS_TOKEN: SecretStr = SecretStr("")
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WABA_ID: str = ""
    BSP_PROVIDER: Literal["meta_direct", "360dialog", "outro"] = "meta_direct"

    # IA
    ANTHROPIC_API_KEY: SecretStr = SecretStr("")
    OPENAI_API_KEY: SecretStr = SecretStr("")
    MODEL_FAST: str = "claude-haiku-5-5"
    MODEL_SMART: str = "claude-sonnet-5-5"
    MODEL_TRANSCRIBE: str = "gpt-4o-mini-transcribe"

    # Google Drive — OAuth da conta do escritório (não conta de serviço)
    GOOGLE_OAUTH_CLIENT_ID: str = ""
    GOOGLE_OAUTH_CLIENT_SECRET: SecretStr = SecretStr("")
    GOOGLE_OAUTH_REFRESH_TOKEN: SecretStr = SecretStr("")
    GOOGLE_DRIVE_ROOT_NAME: str = "Assistente Surminski"

    # Rotina
    PROCESS_INTERVAL_MINUTES: int = Field(default=15, ge=1)
    RETENTION_RAW_MEDIA_DAYS: int = Field(default=30, ge=0)

    LOG_LEVEL: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
