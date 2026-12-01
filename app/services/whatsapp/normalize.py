"""Normalizador de webhooks da Cloud API (coexistência).

Função pura: recebe o payload já decodificado e devolve uma lista de itens
(dataclasses) que `ingest.apply` grava no banco. Não acessa banco nem rede, o que
facilita testar cada formato com fixtures fictícias.

Campos tratados (referências em docs/decisoes.md):
- `messages`: mensagens recebidas do cliente (origem `api`, direção `in`),
  incluindo edição (`type=edit`) e remoção (`type=revoke`). `statuses` é ignorado.
- `smb_message_echoes`: mensagens que a advogada enviou pelo app (origem
  `app_echo`, direção `out`). Edição/remoção chegam no mesmo formato.
- `history`: histórico de até 6 meses em fases e lotes (origem `history`).
  Mídias chegam como `media_placeholder` sem ID; o ID só vem num webhook
  `history` posterior com `value.messages[]`, e apenas para os últimos 14 dias.
  Erro 2593109 = a advogada recusou compartilhar o histórico.
- `smb_app_state_sync`: contatos da agenda do app (`add` cobre inclusão e edição;
  `remove` apaga o nome salvo).
Grupos não são sincronizados na coexistência; qualquer evento de grupo é ignorado.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.domain.models import MessageDirection, MessageOrigin

HISTORY_DECLINED_CODE = 2593109
MEDIA_TYPES = frozenset({"audio", "voice", "image", "video", "document", "sticker"})


# ---------------------------------------------------------------- itens normalizados


@dataclass(frozen=True)
class MediaRef:
    wa_media_id: str | None
    mime_type: str | None = None
    sha256: str | None = None
    caption: str | None = None
    filename: str | None = None

    @property
    def available(self) -> bool:
        return self.wa_media_id is not None


@dataclass(frozen=True)
class MessageUpsert:
    wamid: str
    wa_id: str
    direction: MessageDirection
    origin: MessageOrigin
    type: str
    text: str | None
    sent_at: datetime
    profile_name: str | None = None
    media: MediaRef | None = None


@dataclass(frozen=True)
class MessageEdit:
    original_wamid: str
    wa_id: str
    new_text: str | None
    edited_at: datetime


@dataclass(frozen=True)
class MessageRevoke:
    original_wamid: str
    wa_id: str
    deleted_at: datetime


@dataclass(frozen=True)
class HistoryMediaUpdate:
    """Conteúdo de mídia do histórico que chega depois do placeholder."""

    message: MessageUpsert


@dataclass(frozen=True)
class ContactNameSync:
    wa_id: str
    action: str  # "add" (inclui edição) | "remove"
    saved_name: str | None
    at: datetime


@dataclass(frozen=True)
class HistoryProgress:
    phase: int
    chunk_order: int
    progress: int
    message_count: int


@dataclass(frozen=True)
class Alert:
    code: str
    kind: str
    message_pt: str


NormalizedItem = (
    MessageUpsert
    | MessageEdit
    | MessageRevoke
    | HistoryMediaUpdate
    | ContactNameSync
    | HistoryProgress
    | Alert
)


@dataclass
class NormalizeResult:
    items: list[NormalizedItem] = field(default_factory=list)
    ignored_group: int = 0
    ignored_other: int = 0


# ---------------------------------------------------------------- utilidades


def _ts(value: Any) -> datetime:
    try:
        return datetime.fromtimestamp(int(value), UTC)
    except (TypeError, ValueError):
        return datetime.now(UTC)


def _digits(value: Any) -> str:
    return "".join(ch for ch in str(value) if ch.isdigit())


def _contact_key(phone: Any, user_id: Any = None) -> str | None:
    """wa_id do contato: telefone só com dígitos; sem telefone, o user_id (BSUID)."""
    if phone:
        digits = _digits(phone)
        if digits:
            return digits
    if user_id:
        return f"user:{user_id}"
    return None


def _is_group(obj: dict[str, Any]) -> bool:
    if obj.get("group_id") or obj.get("recipient_type") == "group":
        return True
    ctx = obj.get("context")
    if isinstance(ctx, dict) and ctx.get("group_id"):
        return True
    for key in ("from", "to", "wa_id", "id"):
        val = obj.get(key)
        if isinstance(val, str) and val.endswith("@g.us"):
            return True
    return False


def _join(*parts: Any) -> str:
    return ", ".join(str(p) for p in parts if p not in (None, ""))


def _content(msg: dict[str, Any]) -> tuple[str | None, MediaRef | None]:
    """Texto legível + referência de mídia para cada tipo de mensagem."""
    mtype = msg.get("type", "")
    body = msg.get(mtype) if isinstance(msg.get(mtype), dict) else {}

    if mtype == "text":
        return body.get("body"), None
    if mtype in MEDIA_TYPES:
        media = MediaRef(
            wa_media_id=body.get("id"),
            mime_type=body.get("mime_type"),
            sha256=body.get("sha256"),
            caption=body.get("caption"),
            filename=body.get("filename"),
        )
        return body.get("caption"), media
    if mtype == "media_placeholder":
        return None, MediaRef(wa_media_id=None)
    if mtype == "location":
        coords = _join(body.get("latitude"), body.get("longitude"))
        place = _join(body.get("name"), body.get("address"))
        return f"[Localização] {_join(place, f'({coords})' if coords else None)}", None
    if mtype == "contacts":
        names = [
            (c.get("name") or {}).get("formatted_name") or "sem nome"
            for c in msg.get("contacts", [])
            if isinstance(c, dict)
        ]
        return f"[Contato compartilhado] {_join(*names)}", None
    if mtype == "reaction":
        emoji = body.get("emoji")
        return (f"[Reação {emoji}]" if emoji else "[Reação removida]"), None
    if mtype == "button":
        return body.get("text"), None
    if mtype == "interactive":
        reply = body.get("button_reply") or body.get("list_reply") or {}
        return reply.get("title"), None
    return None, None  # unsupported, system etc.


def _edit_text(edit: dict[str, Any]) -> str | None:
    inner = edit.get("message")
    if not isinstance(inner, dict):
        return None
    text, _ = _content(inner)
    return text


def _message_items(
    msg: dict[str, Any],
    wa_id: str,
    direction: MessageDirection,
    origin: MessageOrigin,
    profile_name: str | None,
) -> list[NormalizedItem]:
    mtype = msg.get("type", "unknown")
    at = _ts(msg.get("timestamp"))
    if mtype == "edit":
        edit = msg.get("edit") or {}
        original = edit.get("original_message_id")
        if not original:
            return []
        return [MessageEdit(original, wa_id, _edit_text(edit), at)]
    if mtype == "revoke":
        original = (msg.get("revoke") or {}).get("original_message_id")
        if not original:
            return []
        return [MessageRevoke(original, wa_id, at)]
    wamid = msg.get("id")
    if not wamid:
        return []
    text, media = _content(msg)
    return [
        MessageUpsert(
            wamid=wamid,
            wa_id=wa_id,
            direction=direction,
            origin=origin,
            type=mtype,
            text=text,
            sent_at=at,
            profile_name=profile_name,
            media=media,
        )
    ]


def _error_alerts(errors: Any) -> list[NormalizedItem]:
    out: list[NormalizedItem] = []
    for err in errors or []:
        if not isinstance(err, dict):
            continue
        code = err.get("code")
        if code == HISTORY_DECLINED_CODE:
            out.append(
                Alert(
                    code=str(HISTORY_DECLINED_CODE),
                    kind="history_declined",
                    message_pt=(
                        "A advogada recusou compartilhar o histórico de conversas do "
                        "WhatsApp Business. Só as mensagens novas serão capturadas. "
                        "Use a importação manual (etapa 04) para o histórico antigo."
                    ),
                )
            )
        else:
            out.append(
                Alert(
                    code=f"meta:{code}",
                    kind="provider_error",
                    message_pt=f"A Meta informou um erro no webhook (código {code}).",
                )
            )
    return out


# ---------------------------------------------------------------- por campo


def _business_number(value: dict[str, Any]) -> str:
    return _digits((value.get("metadata") or {}).get("display_phone_number", ""))


def _field_messages(value: dict[str, Any], res: NormalizeResult) -> None:
    names = {}
    for c in value.get("contacts", []) or []:
        key = _contact_key(c.get("wa_id"), c.get("user_id"))
        if key:
            names[key] = (c.get("profile") or {}).get("name")
    for msg in value.get("messages", []) or []:
        if _is_group(msg):
            res.ignored_group += 1
            continue
        wa_id = _contact_key(msg.get("from"), msg.get("from_user_id"))
        if not wa_id:
            res.ignored_other += 1
            continue
        res.items.extend(
            _message_items(msg, wa_id, MessageDirection.IN, MessageOrigin.API, names.get(wa_id))
        )
    res.items.extend(_error_alerts(value.get("errors")))
    # `statuses` (entregue/lido das mensagens enviadas pela API) não interessa:
    # o sistema não envia mensagens.


def _field_echoes(value: dict[str, Any], res: NormalizeResult) -> None:
    for msg in value.get("message_echoes", []) or []:
        if _is_group(msg):
            res.ignored_group += 1
            continue
        wa_id = _contact_key(msg.get("to"), msg.get("to_user_id"))
        if not wa_id:
            res.ignored_other += 1
            continue
        res.items.extend(
            _message_items(msg, wa_id, MessageDirection.OUT, MessageOrigin.APP_ECHO, None)
        )


def _field_history(value: dict[str, Any], res: NormalizeResult) -> None:
    business = _business_number(value)

    # Webhook posterior com o conteúdo das mídias (últimos 14 dias).
    for msg in value.get("messages", []) or []:
        if _is_group(msg):
            res.ignored_group += 1
            continue
        sender = _digits(msg.get("from", ""))
        out = bool(business) and sender == business
        wa_id = (
            _contact_key(msg.get("to"), msg.get("to_user_id"))
            if out
            else _contact_key(msg.get("from"), msg.get("from_user_id"))
        )
        if not wa_id:
            res.ignored_other += 1
            continue
        direction = MessageDirection.OUT if out else MessageDirection.IN
        for item in _message_items(msg, wa_id, direction, MessageOrigin.HISTORY, None):
            res.items.append(HistoryMediaUpdate(item) if isinstance(item, MessageUpsert) else item)

    for chunk in value.get("history", []) or []:
        res.items.extend(_error_alerts(chunk.get("errors")))
        meta = chunk.get("metadata") or {}
        count = 0
        for thread in chunk.get("threads", []) or []:
            if _is_group(thread):
                res.ignored_group += 1
                continue
            ctx = thread.get("context") or {}
            wa_id = _contact_key(thread.get("id") or ctx.get("wa_id"), ctx.get("user_id"))
            if not wa_id:
                res.ignored_other += 1
                continue
            for msg in thread.get("messages", []) or []:
                if _is_group(msg):
                    res.ignored_group += 1
                    continue
                sender = _digits(msg.get("from", ""))
                direction = (
                    MessageDirection.OUT if business and sender == business else MessageDirection.IN
                )
                new = _message_items(msg, wa_id, direction, MessageOrigin.HISTORY, None)
                count += sum(isinstance(i, MessageUpsert) for i in new)
                res.items.extend(new)
        if meta:
            res.items.append(
                HistoryProgress(
                    phase=int(meta.get("phase", 0)),
                    chunk_order=int(meta.get("chunk_order", 0)),
                    progress=int(meta.get("progress", 0)),
                    message_count=count,
                )
            )


def _field_state_sync(value: dict[str, Any], res: NormalizeResult) -> None:
    for entry in value.get("state_sync", []) or []:
        if entry.get("type") != "contact":
            res.ignored_other += 1
            continue
        contact = entry.get("contact") or {}
        wa_id = _contact_key(contact.get("phone_number"), contact.get("user_id"))
        action = entry.get("action")
        if not wa_id or action not in ("add", "edit", "remove"):
            res.ignored_other += 1
            continue
        name = contact.get("full_name") or contact.get("first_name")
        res.items.append(
            ContactNameSync(
                wa_id=wa_id,
                action="remove" if action == "remove" else "add",
                saved_name=None if action == "remove" else name,
                at=_ts((entry.get("metadata") or {}).get("timestamp")),
            )
        )


_HANDLERS = {
    "messages": _field_messages,
    "smb_message_echoes": _field_echoes,
    "history": _field_history,
    "smb_app_state_sync": _field_state_sync,
}


def normalize(payload: dict[str, Any]) -> NormalizeResult:
    """Transforma um webhook (envelope `entry[].changes[]`) em itens normalizados."""
    res = NormalizeResult()
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            handler = _HANDLERS.get(change.get("field", ""))
            value = change.get("value")
            if handler is None or not isinstance(value, dict):
                res.ignored_other += 1
                continue
            handler(value, res)
    return res
