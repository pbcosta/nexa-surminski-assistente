"""Transcrição de áudio. OpenAI e ffmpeg simulados; um teste usa ffmpeg real se houver.

Somente áudio FICTÍCIO (tom sintético gerado no próprio teste).
"""

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.transcription import audio
from app.services.transcription.audio import (
    TranscriptionConfigError,
    TranscriptionError,
    transcribe,
)
from tests.media_helpers import FakeOpenAI


class FakeFfmpeg:
    """Substitui `audio._run`: ffprobe devolve a duração; ffmpeg cria os trechos."""

    def __init__(self, duration: float = 12.5, segments: int = 1):
        self.duration, self.segments = duration, segments
        self.calls: list[list[str]] = []

    def __call__(self, args):
        self.calls.append(args)
        if "ffprobe" in Path(args[0]).name:
            return SimpleNamespace(stdout=f"{self.duration}\n".encode())
        out = Path(args[-1])
        if "%03d" in out.name:
            for i in range(self.segments):
                (out.parent / f"trecho_{i:03d}.ogg").write_bytes(b"OGG" * 10)
        else:
            out.write_bytes(b"OGG" * 10)
        return SimpleNamespace(stdout=b"")


@pytest.fixture(autouse=True)
def _modelo_atual(monkeypatch):
    """Fixa o modelo dos testes (o .env local pode ter outro)."""
    from app.core.config import get_settings

    monkeypatch.setenv("MODEL_TRANSCRIBE", "gpt-transcribe")
    get_settings.cache_clear()


@pytest.fixture
def ffmpeg(monkeypatch):
    fake = FakeFfmpeg()
    monkeypatch.setattr(audio, "_run", fake)
    return fake


def test_ogg_opus_vai_direto_sem_conversao(ffmpeg):
    api = FakeOpenAI(["Doutora, aqui é um áudio fictício."])
    result = transcribe(b"OggS" + b"0" * 100, "audio/ogg; codecs=opus", client=api)
    assert result.text == "Doutora, aqui é um áudio fictício."
    assert result.duration_seconds == 12.5 and result.segments == 1
    assert [Path(c[0]).name for c in ffmpeg.calls] == ["ffprobe"]
    call = api.calls[0]
    assert call["model"] == "gpt-transcribe" and call["languages"] == ["pt"]
    assert "language" not in call  # a documentação pede para não mandar os dois
    assert call["file_name"].endswith(".ogg")


def test_formato_nao_aceito_e_convertido(ffmpeg):
    api = FakeOpenAI()
    transcribe(b"AMR" * 10, "audio/amr", client=api)
    ff = ffmpeg.calls[1]
    assert Path(ff[0]).name == "ffmpeg" and "libopus" in ff and "-ac" in ff
    assert api.calls[0]["file_name"] == "audio.ogg"


def test_audio_longo_e_dividido_em_trechos(monkeypatch):
    fake = FakeFfmpeg(duration=1500, segments=3)
    monkeypatch.setattr(audio, "_run", fake)
    api = FakeOpenAI(["parte um", "parte dois", "parte três"])
    result = transcribe(b"OggS" * 10, "audio/ogg", client=api)
    assert result.segments == 3 and len(api.calls) == 3
    assert result.text == "parte um\nparte dois\nparte três"
    assert "-segment_time" in fake.calls[1] and "600" in fake.calls[1]


def test_erro_da_api_vira_erro_de_transcricao(ffmpeg):
    import httpx2
    import openai

    req = httpx2.Request("POST", "https://api.openai.com/v1/audio/transcriptions")
    exc = openai.APIStatusError("CONTEUDO", response=httpx2.Response(500, request=req), body=None)
    with pytest.raises(TranscriptionError) as info:
        transcribe(b"OggS", "audio/ogg", client=FakeOpenAI(exc=exc))
    assert "500" in str(info.value) and "CONTEUDO" not in str(info.value)


def test_sem_chave_da_openai(monkeypatch, ffmpeg):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    with pytest.raises(TranscriptionConfigError):
        transcribe(b"OggS", "audio/ogg")
    assert ffmpeg.calls == []  # falha antes de qualquer trabalho


def test_ffmpeg_ausente(monkeypatch):
    monkeypatch.setenv("FFPROBE_BIN", "ffprobe-que-nao-existe")
    with pytest.raises(TranscriptionConfigError):
        transcribe(b"OggS", "audio/ogg", client=FakeOpenAI())


def test_arquivos_temporarios_sao_apagados(ffmpeg, monkeypatch, tmp_path):
    monkeypatch.setattr(audio.tempfile, "tempdir", str(tmp_path))
    transcribe(b"OggS", "audio/ogg", client=FakeOpenAI())
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg não instalado")
def test_ffmpeg_real_com_audio_sintetico(tmp_path):
    """Gera um tom sintético (fictício) em AAC e confere a conversão real."""
    src = tmp_path / "tom.m4a"
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",  # noqa: S607
         "-c:a", "aac", str(src)],
        check=True,
    )  # fmt: skip
    api = FakeOpenAI(["tom"])
    result = transcribe(src.read_bytes(), "audio/aac", client=api)
    assert 2.5 < result.duration_seconds < 3.5
    assert api.calls[0]["file_name"] == "audio.ogg" and api.calls[0]["size"] > 0


def test_modelo_antigo_continua_com_language_no_singular(ffmpeg, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("MODEL_TRANSCRIBE", "gpt-4o-mini-transcribe-2025-12-15")
    get_settings.cache_clear()
    api = FakeOpenAI()
    transcribe(b"OggS" + b"0" * 100, "audio/ogg", client=api)
    call = api.calls[0]
    assert call["language"] == "pt" and "languages" not in call


def test_custo_da_transcricao_por_minuto(ffmpeg, session_factory):
    from sqlalchemy import select

    from app.domain.models import UsageLog

    api = FakeOpenAI()  # usage em tokens, como no exemplo da documentação
    transcribe(b"OggS" + b"0" * 100, "audio/ogg", client=api, session_factory=session_factory)
    with session_factory() as s:
        row = s.scalar(select(UsageLog))
    assert row.model == "gpt-transcribe" and row.audio_seconds == 12.5
    assert float(row.cost_usd) == pytest.approx(12.5 / 60 * 0.0045, abs=1e-6)  # 6 casas
