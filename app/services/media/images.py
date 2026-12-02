"""Preparação de imagens para o modelo de visão (sem IA)."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageOps

from app.services.llm.client import ImageInput

# Lado maior recomendado pela documentação de visão da Anthropic; acima disso a
# imagem é reduzida pela API de qualquer forma (só aumenta o envio).
MAX_SIDE = 1568
JPEG_QUALITY = 85


class ImageReadError(ValueError):
    """Imagem corrompida ou em formato não suportado. Não carrega conteúdo."""


def to_jpeg(img: Image.Image) -> ImageInput:
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return ImageInput(data=buf.getvalue(), media_type="image/jpeg")


def prepare_image(data: bytes) -> ImageInput:
    """Abre, corrige a rotação (EXIF), reduz e recodifica em JPEG (sem metadados)."""
    try:
        with Image.open(BytesIO(data)) as img:
            img.load()
            return to_jpeg(img)
    except (OSError, Image.DecompressionBombError, ValueError):
        raise ImageReadError("imagem ilegível ou em formato não suportado") from None
