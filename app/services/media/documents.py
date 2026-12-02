"""Leitura de PDFs e imagens (RG, CNH, comprovantes, prints).

- PDF com texto: extração local com `pypdf` (sem IA, sem custo).
- PDF escaneado ou com pouco texto (média < `PDF_MIN_CHARS_PER_PAGE` por página):
  as páginas viram imagem (`pypdfium2`) e vão ao `MODEL_FAST` com o pedido
  "transcreva fielmente o texto do documento; não interprete". No máximo
  `PDF_MAX_VISION_PAGES` páginas; o excedente fica anotado no texto.
- Imagem: `MODEL_FAST` com visão devolve o tipo do documento e o texto visível,
  guardados separadamente.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from io import BytesIO

import pypdfium2 as pdfium
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.core.config import get_settings
from app.services.llm.client import ImageInput, load_prompt, vision_call
from app.services.llm.usage import SessionFactory
from app.services.media.images import prepare_image, to_jpeg

logger = logging.getLogger(__name__)

PDF_INSTRUCTION = "Transcreva fielmente o texto do documento; não interprete."
IMAGE_INSTRUCTION = (
    "Descreva o tipo de documento e transcreva fielmente o texto visível, conforme as regras."
)
IMAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "tipo_documento": {"type": "string"},
        "texto": {"type": "string"},
    },
    "required": ["tipo_documento", "texto"],
    "additionalProperties": False,
}
# Renderização: 1568 px no lado maior cabe numa página A4 a ~135 dpi.
RENDER_MAX_SIDE = 1568


class DocumentReadError(ValueError):
    """PDF corrompido ou protegido por senha. Não carrega conteúdo."""


@dataclass(frozen=True)
class PdfResult:
    text: str
    pages: int
    used_vision: bool


@dataclass(frozen=True)
class ImageResult:
    description: str
    text: str


def page_marker(n: int) -> str:
    return f"--- página {n} ---"


def _extract_text(data: bytes) -> list[str]:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentReadError("PDF protegido por senha")
        return [(page.extract_text() or "").strip() for page in reader.pages]
    except (PdfReadError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, DocumentReadError):
            raise
        raise DocumentReadError("PDF ilegível") from None


def render_pages(data: bytes, max_pages: int) -> list[ImageInput]:
    """Renderiza as primeiras páginas em JPEG (lado maior ≤ 1568 px)."""
    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError:
        raise DocumentReadError("PDF ilegível") from None
    try:
        images: list[ImageInput] = []
        for i in range(min(len(pdf), max_pages)):
            page = pdf[i]
            width, height = page.get_size()  # pontos (1/72 pol.)
            scale = RENDER_MAX_SIDE / max(width, height, 1)
            bitmap = page.render(scale=scale)
            images.append(to_jpeg(bitmap.to_pil()))
            page.close()
        return images
    finally:
        pdf.close()


def read_pdf(
    data: bytes,
    *,
    media_id: int | None = None,
    session_factory: SessionFactory | None = None,
    client=None,
) -> PdfResult:
    settings = get_settings()
    page_texts = _extract_text(data)
    n_pages = len(page_texts)
    chars = sum(len(t) for t in page_texts)
    if n_pages and chars / n_pages >= settings.PDF_MIN_CHARS_PER_PAGE:
        text = "\n".join(f"{page_marker(i)}\n{t}" for i, t in enumerate(page_texts, 1))
        return PdfResult(text=text, pages=n_pages, used_vision=False)

    limit = settings.PDF_MAX_VISION_PAGES
    images = render_pages(data, limit)
    if not images:
        return PdfResult(text="", pages=n_pages, used_vision=False)
    text = vision_call(
        system_prompt=load_prompt("transcrever_documento.md"),
        instruction=PDF_INSTRUCTION,
        images=images,
        service="pdf_vision",
        media_id=media_id,
        session_factory=session_factory,
        client=client,
    ).strip()
    if n_pages > limit:
        text += f"\n[páginas {limit + 1} a {n_pages} não transcritas: limite de {limit} páginas]"
    return PdfResult(text=text, pages=n_pages, used_vision=True)


def read_image(
    data: bytes,
    *,
    media_id: int | None = None,
    session_factory: SessionFactory | None = None,
    client=None,
) -> ImageResult:
    image = prepare_image(data)
    raw = vision_call(
        system_prompt=load_prompt("descrever_imagem.md"),
        instruction=IMAGE_INSTRUCTION,
        images=[image],
        service="image_vision",
        media_id=media_id,
        session_factory=session_factory,
        json_schema=IMAGE_SCHEMA,
        client=client,
    )
    parsed = json.loads(raw)
    return ImageResult(
        description=str(parsed.get("tipo_documento", "")).strip()[:200],
        text=str(parsed.get("texto", "")).strip(),
    )
