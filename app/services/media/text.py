"""Texto pesquisável de uma mensagem (item 5 da etapa 03).

Junta o texto digitado, a legenda e o que foi extraído da mídia, marcando a
origem de cada parte. As etapas 05 a 08 usam esta função; a data e a hora vêm
de `Message.sent_at` e o vínculo com a origem, de `Media.message_id`.
A indexação (full-text e vetorial) fica para a etapa 08.
"""

from __future__ import annotations

from app.domain.models import MediaStatus, Message

AUDIO_LABEL = "[áudio transcrito; confira o original]"


def media_label(message_type: str, mime: str | None, description: str | None) -> str:
    mime = (mime or "").lower()
    if message_type in ("audio", "voice") or mime.startswith("audio/"):
        return AUDIO_LABEL
    if description:
        return f"[documento: {description}]"
    if mime == "application/pdf":
        return "[documento PDF]"
    return "[imagem]"


def message_searchable_text(message: Message) -> str:
    """Texto completo da mensagem para busca e para os prompts das próximas etapas."""
    if message.deleted_at is not None:
        return ""
    parts: list[str] = []
    if message.text:
        parts.append(message.text)
    for media in message.media:
        if media.caption:
            parts.append(media.caption)
        has_text = media.extracted_text or media.doc_description
        if has_text and media.status in (MediaStatus.PROCESSED, MediaStatus.PURGED):
            label = media_label(message.type, media.mime_type, media.doc_description)
            parts.append(f"{label}\n{media.extracted_text or ''}".rstrip())
    return "\n".join(parts)
