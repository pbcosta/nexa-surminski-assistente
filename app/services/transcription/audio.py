"""Transcrição de áudio com `MODEL_TRANSCRIBE` (OpenAI), idioma `pt`.

Fluxo:
1. Grava o áudio em claro só num diretório temporário (apagado no fim).
2. `ffprobe` mede a duração.
3. Converte com `ffmpeg` (mono, 16 kHz, Opus em OGG, 32 kbit/s) quando:
   - o formato não é aceito pela API;
   - o arquivo passa de 24 MB (limite da API: 25 MB);
   - a duração passa de `TRANSCRIBE_SEGMENT_SECONDS` (divide em trechos).
4. Transcreve cada trecho e junta os textos na ordem.

Formatos aceitos pela API (conferido em 2026-12-10 para `gpt-transcribe`): flac, mp3,
mp4, mpeg, mpga, m4a, ogg, wav, webm; até 25 MB por arquivo. Ver docs/decisoes.md (D25,
revista na D59).

Idioma: `gpt-transcribe` recebe `languages` (lista) no lugar de `language`; a
documentação pede para não mandar os dois. Os modelos antigos continuam com `language`.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import openai

from app.core.config import get_settings
from app.services.llm.usage import SessionFactory, track_usage

PROVIDER = "openai"
SERVICE = "transcription"
MAX_UPLOAD_BYTES = 24 * 1024 * 1024
FFMPEG_TIMEOUT_SECONDS = 600
API_TIMEOUT_SECONDS = 300.0

# mime (sem parâmetros) -> extensão aceita pela API
ACCEPTED_MIME = {
    "audio/ogg": "ogg",
    "audio/opus": "ogg",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": None,  # AAC cru (ADTS) não é aceito: converte
    "audio/amr": None,
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "webm",
    "audio/flac": "flac",
}


# Modelos (e snapshots) que ainda usam o campo `language` no singular.
_SINGULAR_LANGUAGE = ("whisper-1", "gpt-4o-transcribe", "gpt-4o-mini-transcribe")


def language_params(model: str, language: str) -> dict[str, object]:
    if model.startswith(_SINGULAR_LANGUAGE):
        return {"language": language}
    return {"languages": [language]}


class TranscriptionError(RuntimeError):
    """Falha na transcrição. Não carrega conteúdo."""


class TranscriptionConfigError(TranscriptionError):
    """Credencial ou ferramenta ausente: problema de configuração, não da mídia."""


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    duration_seconds: float | None
    segments: int


def base_mime(mime: str | None) -> str:
    return (mime or "").split(";", 1)[0].strip().lower()


def _run(args: list[str]) -> subprocess.CompletedProcess[bytes]:
    """Executa ffmpeg/ffprobe sem shell. A saída nunca vai para os logs."""
    if shutil.which(args[0]) is None:
        raise TranscriptionConfigError(f"{Path(args[0]).name} não encontrado")
    try:
        return subprocess.run(  # noqa: S603 - argumentos fixos, sem shell
            args, capture_output=True, check=True, timeout=FFMPEG_TIMEOUT_SECONDS
        )
    except subprocess.CalledProcessError:
        raise TranscriptionError(f"{Path(args[0]).name} falhou") from None
    except subprocess.TimeoutExpired:
        raise TranscriptionError(f"{Path(args[0]).name} excedeu o tempo") from None


def probe_duration(path: Path) -> float | None:
    out = _run(
        [
            get_settings().FFPROBE_BIN,
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
    )  # fmt: skip
    try:
        return round(float(out.stdout.decode().strip()), 2)
    except ValueError:
        return None


def _convert(src: Path, out_dir: Path, segment_seconds: int | None) -> list[Path]:
    """Converte para Opus/OGG mono 16 kHz; com `segment_seconds`, divide em trechos."""
    args = [
        get_settings().FFMPEG_BIN,
        "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src),
        "-vn", "-map_metadata", "-1",
        "-ac", "1", "-ar", "16000",
        "-c:a", "libopus", "-b:a", "32k",
    ]  # fmt: skip
    if segment_seconds:
        args += ["-f", "segment", "-segment_time", str(segment_seconds), "-reset_timestamps", "1"]
        args.append(str(out_dir / "trecho_%03d.ogg"))
    else:
        args.append(str(out_dir / "audio.ogg"))
    _run(args)
    parts = sorted(out_dir.glob("trecho_*.ogg")) if segment_seconds else [out_dir / "audio.ogg"]
    parts = [p for p in parts if p.exists() and p.stat().st_size > 0]
    if not parts:
        raise TranscriptionError("ffmpeg não gerou áudio")
    return parts


def prepare_audio(data: bytes, mime: str | None, work_dir: Path) -> tuple[list[Path], float | None]:
    """Grava, mede e converte se preciso. Devolve (trechos, duração total)."""
    mime_base = base_mime(mime)
    ext = ACCEPTED_MIME.get(mime_base)
    src = work_dir / f"original.{ext or 'bin'}"
    src.write_bytes(data)
    duration = probe_duration(src)

    segment_seconds = get_settings().TRANSCRIBE_SEGMENT_SECONDS
    too_long = duration is not None and duration > segment_seconds
    needs_convert = ext is None or len(data) > MAX_UPLOAD_BYTES or too_long
    if not needs_convert:
        return [src], duration

    out_dir = work_dir / "convertido"
    out_dir.mkdir()
    # Divide sempre que for longo ou de duração desconhecida e grande.
    split = too_long or (duration is None and len(data) > MAX_UPLOAD_BYTES)
    parts = _convert(src, out_dir, segment_seconds if split else None)
    if any(p.stat().st_size > MAX_UPLOAD_BYTES for p in parts):
        raise TranscriptionError("trecho de áudio acima do limite da API")
    return parts, duration


def _openai_client() -> openai.OpenAI:
    key = get_settings().OPENAI_API_KEY.get_secret_value()
    if not key:
        raise TranscriptionConfigError("OPENAI_API_KEY ausente")
    return openai.OpenAI(api_key=key, timeout=API_TIMEOUT_SECONDS)


def _transcribe_part(
    client: openai.OpenAI,
    part: Path,
    media_id: int | None,
    session_factory: SessionFactory | None,
    part_seconds: float | None,
) -> str:
    settings = get_settings()
    with track_usage(
        session_factory,
        service=SERVICE,
        provider=PROVIDER,
        model=settings.MODEL_TRANSCRIBE,
        media_id=media_id,
    ) as usage:
        usage.audio_seconds = part_seconds
        try:
            with part.open("rb") as fh:
                result = client.audio.transcriptions.create(
                    model=settings.MODEL_TRANSCRIBE,
                    file=(part.name, fh),
                    **language_params(settings.MODEL_TRANSCRIBE, settings.TRANSCRIBE_LANGUAGE),
                )
        except openai.APIStatusError as exc:
            raise TranscriptionError(f"erro da API OpenAI (status {exc.status_code})") from None
        except openai.APIConnectionError:
            raise TranscriptionError("falha de conexão com a API OpenAI") from None
        info = getattr(result, "usage", None)
        if info is not None:
            if getattr(info, "type", None) == "tokens":
                usage.add_tokens(
                    getattr(info, "input_tokens", None), getattr(info, "output_tokens", None)
                )
            elif getattr(info, "type", None) == "duration":
                usage.audio_seconds = getattr(info, "seconds", None) or part_seconds
        return (result.text or "").strip()


def transcribe(
    data: bytes,
    mime: str | None,
    *,
    media_id: int | None = None,
    session_factory: SessionFactory | None = None,
    client: openai.OpenAI | None = None,
) -> TranscriptionResult:
    """Transcreve um áudio."""
    api = client or _openai_client()
    with tempfile.TemporaryDirectory(prefix="surminski-audio-") as tmp:
        parts, duration = prepare_audio(data, mime, Path(tmp))
        texts: list[str] = []
        for part in parts:
            part_seconds = duration if len(parts) == 1 else probe_duration(part)
            texts.append(_transcribe_part(api, part, media_id, session_factory, part_seconds))
    text = "\n".join(t for t in texts if t)
    return TranscriptionResult(text=text, duration_seconds=duration, segments=len(parts))
