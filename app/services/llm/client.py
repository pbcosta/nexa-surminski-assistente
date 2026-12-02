"""Cliente fino da API Anthropic: visão (imagens e páginas de PDF) e texto curto.

- Modelo vem de `MODEL_FAST` (config). Nenhum nome de modelo fora de `config.py`.
- Toda chamada grava `UsageLog` (tokens e duração), com sucesso ou com erro.
- O conteúdo enviado e recebido nunca vai para os logs.
- O SDK já repete 429/5xx com recuo; aqui não há retentativa extra. As novas
  tentativas da mídia ficam a cargo do processador (até MEDIA_MAX_ATTEMPTS).
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import anthropic

from app.core.config import get_settings
from app.services.llm.usage import SessionFactory, track_usage

PROMPTS_DIR = Path(__file__).parent / "prompts"
PROVIDER = "anthropic"
MAX_TOKENS = 16000


class LLMError(RuntimeError):
    """Falha na chamada ao modelo. Não carrega conteúdo."""


class LLMConfigError(LLMError):
    """Credencial ausente: problema de configuração, não da mídia."""


class LLMRefusalError(LLMError):
    """O modelo recusou a solicitação (stop_reason = refusal)."""


@dataclass(frozen=True)
class ImageInput:
    data: bytes
    media_type: str  # image/jpeg, image/png, image/webp ou image/gif


@lru_cache
def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / name).read_text(encoding="utf-8")


def _client() -> anthropic.Anthropic:
    key = get_settings().ANTHROPIC_API_KEY.get_secret_value()
    if not key:
        raise LLMConfigError("ANTHROPIC_API_KEY ausente")
    return anthropic.Anthropic(api_key=key)


def _image_block(img: ImageInput) -> dict[str, Any]:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": img.media_type,
            "data": base64.standard_b64encode(img.data).decode("ascii"),
        },
    }


def vision_call(
    *,
    system_prompt: str,
    instruction: str,
    images: list[ImageInput],
    service: str,
    media_id: int | None,
    session_factory: SessionFactory | None,
    json_schema: dict[str, Any] | None = None,
    client: anthropic.Anthropic | None = None,
) -> str:
    """Envia imagens + instrução ao MODEL_FAST e devolve o texto da resposta.

    Com `json_schema`, usa saída estruturada (`output_config.format`) e devolve o
    JSON em texto (o chamador faz `json.loads`).
    """
    content: list[dict[str, Any]] = [_image_block(i) for i in images]
    content.append({"type": "text", "text": instruction})
    return _call(system_prompt, content, service, media_id, session_factory, json_schema, client)


def text_call(
    *,
    system_prompt: str,
    text: str,
    service: str,
    session_factory: SessionFactory | None,
    json_schema: dict[str, Any] | None = None,
    client: anthropic.Anthropic | None = None,
) -> str:
    """Envia texto ao MODEL_FAST. Mesmas regras de `vision_call`."""
    content = [{"type": "text", "text": text}]
    return _call(system_prompt, content, service, None, session_factory, json_schema, client)


def _call(
    system_prompt: str,
    content: list[dict[str, Any]],
    service: str,
    media_id: int | None,
    session_factory: SessionFactory | None,
    json_schema: dict[str, Any] | None,
    client: anthropic.Anthropic | None,
) -> str:
    model = get_settings().MODEL_FAST
    output_config: dict[str, Any] = {"effort": "low"}  # tarefas diretas, sem raciocínio longo
    if json_schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": json_schema}

    api = client or _client()  # fora do registro de uso: sem chave, não houve chamada
    with track_usage(
        session_factory, service=service, provider=PROVIDER, model=model, media_id=media_id
    ) as usage:
        try:
            response = api.messages.create(
                model=model,
                max_tokens=MAX_TOKENS,
                system=system_prompt,
                messages=[{"role": "user", "content": content}],
                output_config=output_config,
            )
        except anthropic.APIStatusError as exc:
            raise LLMError(f"erro da API Anthropic (status {exc.status_code})") from None
        except anthropic.APIConnectionError:
            raise LLMError("falha de conexão com a API Anthropic") from None
        usage.add_tokens(response.usage.input_tokens, response.usage.output_tokens)
        if response.stop_reason == "refusal":
            raise LLMRefusalError("o modelo recusou a solicitação")
        if response.stop_reason == "max_tokens":
            raise LLMError("resposta truncada (max_tokens)")
        text = "".join(b.text for b in response.content if b.type == "text")
        if json_schema is not None:
            try:
                json.loads(text)
            except ValueError:
                raise LLMError("resposta não é JSON válido") from None
        return text
