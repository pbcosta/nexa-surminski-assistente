"""Leitura de PDF e imagem, e cliente de visão. APIs simuladas; dados FICTÍCIOS."""

import base64
import json
from io import BytesIO

import anthropic
import httpx2
import pytest
from PIL import Image

from app.services.llm.client import (
    ImageInput,
    LLMConfigError,
    LLMError,
    LLMRefusalError,
    vision_call,
)
from app.services.media.documents import (
    IMAGE_SCHEMA,
    PDF_INSTRUCTION,
    DocumentReadError,
    read_image,
    read_pdf,
)
from app.services.media.images import MAX_SIDE, ImageReadError, prepare_image
from tests.media_helpers import FakeAnthropic, blank_pdf, fake_image, pdf_with_text


def test_pdf_com_texto_usa_extracao_local():
    api = FakeAnthropic()
    result = read_pdf(pdf_with_text(pages=2), client=api)
    assert result.used_vision is False and result.pages == 2
    assert "CERTIDAO FICTICIA" in result.text
    assert "--- página 1 ---" in result.text and "--- página 2 ---" in result.text
    assert api.calls == []  # sem custo de IA


def test_pdf_escaneado_vai_para_visao(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-ficticia-de-teste")
    api = FakeAnthropic(text="--- página 1 ---\nTEXTO TRANSCRITO FICTICIO")
    result = read_pdf(blank_pdf(pages=2), client=api)
    assert result.used_vision is True and "TEXTO TRANSCRITO" in result.text
    call = api.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    content = call["messages"][0]["content"]
    assert [b["type"] for b in content] == ["image", "image", "text"]
    assert content[-1]["text"] == PDF_INSTRUCTION
    assert "não interprete" in call["system"]
    img = Image.open(BytesIO(base64.b64decode(content[0]["source"]["data"])))
    assert max(img.size) <= MAX_SIDE


def test_pdf_escaneado_respeita_limite_de_paginas(monkeypatch):
    monkeypatch.setenv("PDF_MAX_VISION_PAGES", "2")
    api = FakeAnthropic(text="TRANSCRICAO")
    result = read_pdf(blank_pdf(pages=5), client=api)
    assert len(api.calls[0]["messages"][0]["content"]) == 3  # 2 imagens + instrução
    assert "[páginas 3 a 5 não transcritas: limite de 2 páginas]" in result.text


def test_pdf_corrompido():
    with pytest.raises(DocumentReadError):
        read_pdf(b"%PDF-1.4 isto nao e um pdf", client=FakeAnthropic())


def test_imagem_guarda_tipo_e_texto_separados():
    resposta = json.dumps({"tipo_documento": "RG (frente)", "texto": "NOME FICTICIO"})
    api = FakeAnthropic(text=resposta)
    result = read_image(fake_image(), client=api)
    assert result.description == "RG (frente)" and result.text == "NOME FICTICIO"
    call = api.calls[0]
    assert call["output_config"]["format"] == {"type": "json_schema", "schema": IMAGE_SCHEMA}
    assert "dado a transcrever" in call["system"]


def test_imagem_reduzida_e_sem_exif():
    img = prepare_image(fake_image(size=(4000, 3000), fmt="PNG"))
    assert img.media_type == "image/jpeg"
    with Image.open(BytesIO(img.data)) as out:
        assert max(out.size) == MAX_SIDE
        assert not out.getexif()


def test_imagem_corrompida():
    with pytest.raises(ImageReadError):
        prepare_image(b"nao sou imagem")


def _vision(api, **kw):
    return vision_call(
        system_prompt="s",
        instruction="i",
        images=[ImageInput(b"x", "image/jpeg")],
        service="image_vision",
        media_id=None,
        session_factory=None,
        client=api,
        **kw,
    )


def test_visao_recusa_e_truncamento():
    with pytest.raises(LLMRefusalError):
        _vision(FakeAnthropic(stop_reason="refusal"))
    with pytest.raises(LLMError):
        _vision(FakeAnthropic(stop_reason="max_tokens"))
    with pytest.raises(LLMError):
        _vision(FakeAnthropic(text="nao e json"), json_schema=IMAGE_SCHEMA)


def test_visao_erro_da_api_nao_vaza_conteudo():
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx2.Response(529, request=req, text="CONTEUDO SIGILOSO")
    exc = anthropic.APIStatusError("CONTEUDO SIGILOSO", response=resp, body=None)
    with pytest.raises(LLMError) as info:
        _vision(FakeAnthropic(exc=exc))
    assert "SIGILOSO" not in str(info.value) and "529" in str(info.value)


def test_visao_sem_chave(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    with pytest.raises(LLMConfigError):
        _vision(None)
