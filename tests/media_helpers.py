"""Apoio aos testes de mídia (etapa 03). Somente dados FICTÍCIOS.

Gera PDFs, imagens e respostas de API falsas sem arquivos binários no repositório.
"""

from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

from PIL import Image, ImageDraw
from pypdf import PdfWriter
from sqlalchemy import select

from app.domain.models import Contact, ContactClassification, Media
from app.services.whatsapp.ingest import process_pending, store_raw_event
from scripts.simulate_webhook import dumps, scenarios

CLIENTE_FAM = "5551911110000"  # contato fictício dos cenários
TEXTO_PDF = "CERTIDAO FICTICIA DE TESTE - documento ficticio sem valor legal. " * 3


# ---------------------------------------------------------------- arquivos fictícios


def pdf_with_text(text: str = TEXTO_PDF, pages: int = 1) -> bytes:
    """PDF mínimo com texto extraível (Helvetica), escrito à mão."""
    objs: list[bytes] = []
    kids = " ".join(f"{3 + i * 2} 0 R" for i in range(pages))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>".encode())
    font_obj = 3 + pages * 2
    for _ in range(pages):
        content_obj = len(objs) + 2
        objs.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                f"/Resources << /Font << /F1 {font_obj} 0 R >> >> /Contents {content_obj} 0 R >>"
            ).encode()
        )
        safe = text.replace("\\", "").replace("(", "").replace(")", "")
        lines = [safe[i : i + 80] for i in range(0, len(safe), 80)]
        ops = "BT /F1 10 Tf 40 800 Td 14 TL " + " ".join(f"({ln}) '" for ln in lines) + " ET"
        stream = ops.encode("latin-1")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(f"{n} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


def blank_pdf(pages: int = 1) -> bytes:
    """PDF sem texto (simula documento escaneado)."""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def fake_image(size: tuple[int, int] = (2400, 1600), fmt: str = "JPEG") -> bytes:
    img = Image.new("RGB", size, "white")
    ImageDraw.Draw(img).text((50, 50), "DOCUMENTO FICTICIO", fill="black")
    buf = BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


# ---------------------------------------------------------------- APIs falsas


class FakeAnthropic:
    """Imita `client.messages.create` do SDK da Anthropic."""

    def __init__(self, text: str = "texto", stop_reason: str = "end_turn", exc=None):
        self.calls: list[dict] = []
        self._text, self._stop, self._exc = text, stop_reason, exc
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self._exc is not None:
            raise self._exc
        return SimpleNamespace(
            stop_reason=self._stop,
            content=[SimpleNamespace(type="text", text=self._text)],
            usage=SimpleNamespace(input_tokens=1200, output_tokens=80),
        )


class FakeOpenAI:
    """Imita `client.audio.transcriptions.create` do SDK da OpenAI."""

    def __init__(self, texts: list[str] | None = None, exc=None, usage=None):
        self.calls: list[dict] = []
        self._texts = list(texts or ["transcrição fictícia"])
        self._exc = exc
        self._usage = usage or SimpleNamespace(type="tokens", input_tokens=300, output_tokens=40)
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        name, fh = kwargs["file"]
        self.calls.append({**kwargs, "file_name": name, "size": len(fh.read())})
        if self._exc is not None:
            raise self._exc
        text = self._texts.pop(0) if len(self._texts) > 1 else self._texts[0]
        return SimpleNamespace(text=text, usage=self._usage)


class FakeProvider:
    """Provedor do WhatsApp falso: devolve bytes fictícios por media_id."""

    name = "fake"

    def __init__(self, files: dict[str, bytes] | None = None, exc=None):
        self.files = files or {}
        self.exc = exc
        self.calls: list[str] = []

    def download_media(self, media_id: str):
        self.calls.append(media_id)
        if self.exc is not None:
            raise self.exc
        return self.files.get(media_id, b"conteudo ficticio " + media_id.encode()), None


# ---------------------------------------------------------------- banco


def feed(session_factory, *names: str):
    sc = scenarios()
    with session_factory() as s:
        for name in names:
            store_raw_event(s, dumps(sc[name]), "meta_direct")
    return process_pending(session_factory)


def set_classification(session_factory, classification=None, excluded=None) -> None:
    with session_factory() as s:
        for c in s.scalars(select(Contact)).all():
            if classification is not None:
                c.classification = classification
            if excluded is not None:
                c.excluded = excluded
        s.commit()


def all_media(session_factory) -> list[Media]:
    with session_factory() as s:
        return list(s.scalars(select(Media).order_by(Media.id)).all())


def make_client(session_factory) -> None:
    set_classification(session_factory, ContactClassification.CLIENT)
