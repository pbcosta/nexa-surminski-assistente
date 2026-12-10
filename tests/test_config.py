import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings

ENV_EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"


def _env_example_keys(commented: bool = True) -> dict[str, str]:
    """Variáveis do .env.example. `commented` inclui o bloco "Desligado nesta fase"."""
    pattern = r"^(?:# )?([A-Z0-9_]+)=(.*)$" if commented else r"^([A-Z0-9_]+)=(.*)$"
    keys = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        m = re.match(pattern, line)
        if m:
            keys[m.group(1)] = m.group(2)
    return keys


def test_env_example_whatsapp_desligado_e_comentado():
    active = _env_example_keys(commented=False)
    assert active["WHATSAPP_CLOUD_ENABLED"] == "false"
    for k in _env_example_keys():
        if k.startswith(("WHATSAPP_", "D360_")) and k != "WHATSAPP_CLOUD_ENABLED":
            assert k not in active, f"{k} deveria estar no bloco comentado"
    assert "WABA_ID" not in active and "BSP_PROVIDER" not in active


def test_env_example_tem_oauth_do_google_e_nenhuma_conta_de_servico():
    keys = _env_example_keys()
    for k in ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "GOOGLE_OAUTH_REFRESH_TOKEN"):
        assert k in keys
    assert "GOOGLE_SERVICE_ACCOUNT_JSON" not in keys
    assert "DRIVE_FOLDER_ID" not in keys
    assert not any("SERVICE_ACCOUNT" in k for k in keys)


def test_env_example_nao_traz_segredos_preenchidos():
    keys = _env_example_keys()
    secrets = [
        "ENCRYPTION_KEY", "POSTGRES_PASSWORD", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN",
        "WHATSAPP_ACCESS_TOKEN", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
        "GOOGLE_OAUTH_CLIENT_SECRET", "GOOGLE_OAUTH_REFRESH_TOKEN", "WHATSAPP_WEBHOOK_SECRET",
        "D360_API_KEY", "SMTP_PASSWORD",
    ]  # fmt: skip
    for k in secrets:
        assert keys[k] == "", f"{k} não pode ter valor no .env.example"


def test_env_example_cobre_todas_as_variaveis_do_settings():
    keys = _env_example_keys()
    faltando = set(Settings.model_fields) - set(keys) - {"MEDIA_DIR"}
    assert not faltando


def test_defaults_dos_modelos_e_rotina(monkeypatch):
    for k in ("MODEL_FAST", "MODEL_SMART", "MODEL_TRANSCRIBE"):
        monkeypatch.delenv(k, raising=False)
    s = Settings(_env_file=None)
    assert s.MODEL_FAST == "claude-haiku-5-5"
    assert s.MODEL_SMART == "claude-sonnet-5-5"
    assert s.MODEL_TRANSCRIBE == "gpt-4o-mini-transcribe"
    assert s.PROCESS_INTERVAL_MINUTES == 15
    assert s.RETENTION_RAW_MEDIA_DAYS == 30
    assert s.GOOGLE_DRIVE_ROOT_NAME == "Assistente Surminski"


def test_bsp_provider_invalido_e_rejeitado(monkeypatch):
    monkeypatch.setenv("BSP_PROVIDER", "baileys")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_encryption_key_obrigatoria(monkeypatch):
    monkeypatch.delenv("ENCRYPTION_KEY")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_segredos_nao_aparecem_no_repr(monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "1//token-ficticio-de-teste")
    s = Settings(_env_file=None)
    assert "token-ficticio" not in repr(s)
    assert s.GOOGLE_OAUTH_REFRESH_TOKEN.get_secret_value() == "1//token-ficticio-de-teste"


def test_env_example_precos_iguais_ao_padrao(monkeypatch):
    """O JSON de preços do .env.example precisa ser lido e bater com o padrão."""
    import json

    keys = _env_example_keys()
    assert json.loads(keys["LLM_PRICES_USD"]) == Settings.model_fields["LLM_PRICES_USD"].default
