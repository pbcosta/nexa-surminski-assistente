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

    # WhatsApp Cloud API (coexistência) — somente leitura. DESLIGADA nesta fase (D40):
    # a entrada é só o .zip exportado pela advogada. Com False, o webhook não existe,
    # os jobs de eventos brutos não rodam e nenhuma variável abaixo é exigida.
    WHATSAPP_CLOUD_ENABLED: bool = False
    WHATSAPP_APP_SECRET: SecretStr = SecretStr("")
    WHATSAPP_VERIFY_TOKEN: SecretStr = SecretStr("")
    WHATSAPP_ACCESS_TOKEN: SecretStr = SecretStr("")
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WABA_ID: str = ""
    BSP_PROVIDER: Literal["meta_direct", "360dialog", "outro"] = "meta_direct"
    # Graph API (meta_direct). Confirme a versão vigente na documentação da Meta.
    WHATSAPP_GRAPH_BASE_URL: str = "https://graph.facebook.com"
    WHATSAPP_GRAPH_VERSION: str = "v24.0"
    # 360dialog: segredo longo e aleatório que acompanha cada webhook (cabeçalho
    # X-Webhook-Secret ou ?token= na URL). Ver docs/decisoes.md (D13).
    WHATSAPP_WEBHOOK_SECRET: SecretStr = SecretStr("")
    D360_API_KEY: SecretStr = SecretStr("")
    D360_BASE_URL: str = "https://waba-v2.360dialog.io"

    # IA
    ANTHROPIC_API_KEY: SecretStr = SecretStr("")
    OPENAI_API_KEY: SecretStr = SecretStr("")
    MODEL_FAST: str = "claude-haiku-5-5"
    MODEL_SMART: str = "claude-sonnet-5-5"
    MODEL_TRANSCRIBE: str = "gpt-transcribe"

    # Google Drive — OAuth da conta do escritório (não conta de serviço)
    GOOGLE_OAUTH_CLIENT_ID: str = ""
    GOOGLE_OAUTH_CLIENT_SECRET: SecretStr = SecretStr("")
    GOOGLE_OAUTH_REFRESH_TOKEN: SecretStr = SecretStr("")
    GOOGLE_DRIVE_ROOT_NAME: str = "Assistente Surminski"

    # Rotina
    PROCESS_INTERVAL_MINUTES: int = Field(default=15, ge=1)
    # Normalização dos eventos brutos (sem IA): rápida e barata.
    RAW_EVENTS_INTERVAL_SECONDS: int = Field(default=60, ge=5)
    # Dias, contados a partir do fim do processamento, para apagar o arquivo bruto.
    # 0 = apaga no primeiro expurgo depois de processar. Textos extraídos ficam.
    RETENTION_RAW_MEDIA_DAYS: int = Field(default=30, ge=0)
    RETENTION_PURGE_HOUR: int = Field(default=3, ge=0, le=23)

    # Mídia (etapa 03)
    MEDIA_MAX_ATTEMPTS: int = Field(default=3, ge=1)
    TRANSCRIBE_LANGUAGE: str = "pt"
    # Áudios mais longos são divididos em trechos (segundos).
    TRANSCRIBE_SEGMENT_SECONDS: int = Field(default=600, ge=30)
    # PDF com menos caracteres por página que isso é tratado como escaneado.
    PDF_MIN_CHARS_PER_PAGE: int = Field(default=100, ge=0)
    PDF_MAX_VISION_PAGES: int = Field(default=20, ge=1)
    # Painel: HTTP Basic PROVISÓRIO (a etapa 11 troca por login + 2FA e remove). Sem
    # usuário ou com senha de menos de 16 caracteres, o painel recusa tudo.
    PANEL_USER: str = ""
    PANEL_PASSWORD: SecretStr = SecretStr("")

    # Importação de conversas exportadas (etapa 04)
    IMPORT_MAX_ZIP_MB: int = Field(default=1024, ge=1)
    IMPORT_MAX_UNZIPPED_MB: int = Field(default=2048, ge=1)
    # Importação sem confirmação da advogada é descartada depois deste prazo.
    IMPORT_CONFIRM_HOURS: int = Field(default=72, ge=1)
    IMPORT_INTERVAL_SECONDS: int = Field(default=60, ge=5)

    # Modo exportação (etapa 05b)
    # Token de envio do atalho do iPhone: validade em dias (aviso 15 dias antes).
    UPLOAD_TOKEN_DAYS: int = Field(default=180, ge=1, le=365)
    UPLOAD_TOKEN_MAX_PER_HOUR: int = Field(default=30, ge=1, le=500)
    # Prazo para "Desfazer" uma importação.
    IMPORT_UNDO_DAYS: int = Field(default=7, ge=1, le=30)
    # Cliente/lead sem importação há mais que isso: "Conversas desatualizadas".
    EXPORT_STALE_DAYS: int = Field(default=7, ge=1)

    # Classificação de contatos (etapa 05)
    CLASSIFY_MIN_CONFIDENCE: float = Field(default=0.8, ge=0.5, le=1)
    CLASSIFY_MIN_MESSAGES: int = Field(default=3, ge=1)
    CLASSIFY_MAX_WAIT_HOURS: int = Field(default=24, ge=0)
    CLASSIFY_QUIET_MINUTES: int = Field(default=10, ge=0)
    CLASSIFY_BATCH: int = Field(default=50, ge=1)
    CLASSIFY_MAX_ATTEMPTS: int = Field(default=3, ge=1)
    # Amostra enviada à IA (sempre com CPF, e-mail e telefone mascarados).
    CLASSIFY_SAMPLE_FIRST: int = Field(default=10, ge=0, le=100)
    CLASSIFY_SAMPLE_LAST: int = Field(default=30, ge=1, le=100)
    CLASSIFY_SAMPLE_MAX_CHARS: int = Field(default=9000, ge=500, le=9000)
    # Prazos declarados no inventário da LGPD: nunca passam de 72 h.
    PERSONAL_PURGE_GRACE_HOURS: int = Field(default=72, ge=0, le=72)
    RAW_EVENT_PAYLOAD_RETENTION_HOURS: int = Field(default=0, ge=0, le=72)
    PURGE_CONTACTS_INTERVAL_SECONDS: int = Field(default=60, ge=5)

    # Cadastro de clientes (etapa 06). Teto de chamadas à IA por contato e por rodada:
    # o restante fica para a varredura seguinte (D48).
    REGISTRATION_MAX_CALLS_PER_RUN: int = Field(default=20, ge=1, le=200)
    REGISTRATION_CHUNK_MAX_CHARS: int = Field(default=12000, ge=1000, le=100000)
    # Mensagens vizinhas enviadas junto com a que tem sinal de dado cadastral.
    REGISTRATION_CONTEXT_MESSAGES: int = Field(default=3, ge=0, le=20)
    REGISTRATION_BATCH: int = Field(default=20, ge=1)
    REGISTRATION_MAX_ATTEMPTS: int = Field(default=3, ge=1)

    # Registro diário e ficha do caso (etapa 07, D53 a D58).
    # Teto de chamadas à IA por contato a cada rodada (logo após a importação ou na
    # varredura). O que passar fica para as varreduras seguintes, do dia mais recente
    # para o mais antigo.
    IMPORT_MAX_LLM_CALLS: int = Field(default=40, ge=2, le=500)
    # Dias curtos e seguidos vão juntos numa chamada, até este tamanho e número de dias.
    DAILY_LOG_CHUNK_MAX_CHARS: int = Field(default=12000, ge=1000, le=100000)
    DAILY_LOG_MAX_DAYS_PER_CALL: int = Field(default=10, ge=1, le=31)
    # Dia com mais mensagens que isto vai sozinho, com MODEL_SMART.
    DAILY_LOG_SMART_THRESHOLD: int = Field(default=40, ge=1)
    # Áudio ou documento ainda em leitura segura o dia por até este prazo.
    DAILY_LOG_MEDIA_WAIT_HOURS: int = Field(default=6, ge=0, le=72)
    CASE_FILES_BATCH: int = Field(default=20, ge=1)
    CASE_FILES_MAX_ATTEMPTS: int = Field(default=3, ge=1)
    # Teto diário GLOBAL de gasto com IA (todas as APIs, dia de São Paulo). Atingido, a
    # fila de resumos pausa até o dia seguinte e a NEXA recebe um e-mail sem conteúdo.
    LLM_DAILY_BUDGET_USD: float = Field(default=5.0, gt=0)
    # Preço por milhão de tokens (US$), por modelo. Conferir na página de preços de cada
    # fornecedor (URLs em docs/decisoes.md, D57 e D59). Com "per_minute" e duração
    # conhecida, o custo é por minuto (gpt-transcribe é cobrado pela duração do áudio).
    LLM_PRICES_USD: dict[str, dict[str, float]] = {
        "claude-haiku-5-5": {
            "input": 0.10,
            "output": 0.50,
            "cache_read": 0.01,
            "cache_write": 0.125,
        },
        "claude-sonnet-5-5": {
            "input": 2.00,
            "output": 10.00,
            "cache_read": 0.10,
            "cache_write": 2.50,
        },
        "gpt-transcribe": {"per_minute": 0.0045},
        # Anterior (desligado pela OpenAI em 26/02/2027), mantido para trocas de volta.
        "gpt-4o-mini-transcribe": {"input": 1.25, "output": 5.00},
    }

    # Alertas técnicos por e-mail para a NEXA (sem nomes nem conteúdo). Sem SMTP_HOST ou
    # ALERT_EMAIL_TO, o alerta fica só no painel e no log.
    ALERT_EMAIL_TO: str = ""
    SMTP_HOST: str = ""
    SMTP_PORT: int = Field(default=587, ge=1, le=65535)
    SMTP_USER: str = ""
    SMTP_PASSWORD: SecretStr = SecretStr("")
    SMTP_FROM: str = ""
    # starttls (porta 587) ou ssl (porta 465). Sem criptografia não é aceito.
    SMTP_SECURITY: Literal["starttls", "ssl"] = "starttls"

    FFMPEG_BIN: str = "ffmpeg"
    FFPROBE_BIN: str = "ffprobe"

    LOG_LEVEL: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
