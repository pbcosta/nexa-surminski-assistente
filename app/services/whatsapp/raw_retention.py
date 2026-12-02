"""Prazo do payload dos eventos brutos (decisão de 2026-12-02).

- Processado com sucesso: payload apagado após RAW_EVENT_PAYLOAD_RETENTION_HOURS
  (0 = na mesma transação). O hash fica, então a idempotência não muda.
- Contato bloqueado (pessoal, em carência ou excluído): só ID e hash. Em lote com
  vários contatos, os trechos do bloqueado são removidos e o resto segue na fila.
- Com falha: fica até o sucesso, com teto de 72 h desde a primeira falha.
- Ainda não tentado: nunca vence (apagar perderia mensagem de cliente não lida).
"""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import hmac_digest
from app.domain.models import Contact, ContactClassification, RawEvent
from app.services.whatsapp.normalize import (
    HistoryMediaUpdate,
    NormalizeResult,
    contact_key,
    normalize,
)

logger = logging.getLogger(__name__)

FAILED_CAP = timedelta(hours=72)
_BATCH = 100


# ---------------------------------------------------------------- quem aparece


def wa_ids(result: NormalizeResult) -> set[str]:
    out = set()
    for item in result.items:
        source = item.message if isinstance(item, HistoryMediaUpdate) else item
        wa_id = getattr(source, "wa_id", None)
        if wa_id:
            out.add(wa_id)
    return out


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def _loose_ids(payload: Any) -> set[str]:
    """Formato desconhecido: tudo que parece telefone."""
    found = set()
    for value in _strings(payload):
        digits = value.lstrip("+")
        if digits.isdigit() and 10 <= len(digits) <= 15:
            found.add(digits)
    return found


def blocked_ids(session: Session, ids: set[str]) -> dict[str, bool]:
    """wa_ids bloqueados → True se o conteúdo já foi apagado."""
    if not ids:
        return {}
    by_hash = {hmac_digest(i): i for i in ids}
    rows = session.execute(
        select(Contact.wa_id_hash, Contact.content_purged_at, Contact.excluded).where(
            Contact.wa_id_hash.in_(by_hash),
            or_(
                Contact.excluded.is_(True),
                Contact.classification == ContactClassification.PERSONAL,
            ),
        )
    )
    return {by_hash[h]: purged is not None or excluded for h, purged, excluded in rows}


# ---------------------------------------------------------------- remoção


def redact(payload: dict[str, Any], blocked: dict[str, bool]) -> dict[str, Any]:
    """Tira do payload os trechos dos contatos bloqueados.

    A remoção de mensagem (`revoke`) de contato em carência é mantida, para o texto
    apagado não voltar no "Desfazer". Ela não carrega conteúdo.
    """
    out = copy.deepcopy(payload)

    def hit(*keys: str | None) -> list[str]:
        return [k for k in keys if k in blocked]

    def keep(msg: Any, *keys: str | None) -> bool:
        found = hit(*keys)
        return not found or (
            isinstance(msg, dict)
            and msg.get("type") == "revoke"
            and not any(blocked[k] for k in found)
        )

    def sender(m: dict) -> str | None:
        return contact_key(m.get("from"), m.get("from_user_id"))

    def target(m: dict) -> str | None:
        return contact_key(m.get("to"), m.get("to_user_id"))

    for entry in out.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            for name in ("messages", "message_echoes"):
                if value.get(name):
                    value[name] = [m for m in value[name] if keep(m, sender(m), target(m))]
            if value.get("contacts"):
                value["contacts"] = [
                    c
                    for c in value["contacts"]
                    if not hit(contact_key(c.get("wa_id")), contact_key(None, c.get("user_id")))
                ]
            if value.get("statuses"):
                value["statuses"] = [
                    s
                    for s in value["statuses"]
                    if not hit(contact_key(s.get("recipient_id"), s.get("recipient_user_id")))
                ]
            if value.get("state_sync"):
                value["state_sync"] = [
                    e
                    for e in value["state_sync"]
                    if not hit(
                        contact_key(
                            (e.get("contact") or {}).get("phone_number"),
                            (e.get("contact") or {}).get("user_id"),
                        )
                    )
                ]
            for chunk in value.get("history") or []:
                threads = []
                for thread in chunk.get("threads") or []:
                    ctx = thread.get("context") or {}
                    key = contact_key(thread.get("id") or ctx.get("wa_id"), ctx.get("user_id"))
                    if hit(key):
                        thread["messages"] = [
                            m for m in thread.get("messages") or [] if keep(m, key)
                        ]
                        if not thread["messages"]:
                            continue
                    threads.append(thread)
                if "threads" in chunk:
                    chunk["threads"] = threads
    return out


def clean(session: Session, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """Decide o que guardar: ('keep', None), ('redacted', novo), ('empty'|'unsafe', None)."""
    try:
        blocked = blocked_ids(session, wa_ids(normalize(payload)))
        # Também quem só aparece em status, contatos ou grupos.
        loose = blocked_ids(session, _loose_ids(_envelope_only(payload)))
    except (AttributeError, KeyError, TypeError, ValueError):
        if blocked_ids(session, _loose_ids(payload)):
            return "unsafe", None
        return "keep", None
    blocked = {**loose, **blocked}
    if not blocked:
        return "keep", None
    try:
        cleaned = redact(payload, blocked)
        result = normalize(cleaned)
    except (AttributeError, KeyError, TypeError, ValueError):
        return "unsafe", None
    if any(blocked.get(i, False) for i in wa_ids(result)):
        return "unsafe", None
    if not result.items:
        return "empty", None
    return "redacted", cleaned


def _envelope_only(payload: dict[str, Any]) -> list[Any]:
    """Identificadores fora do conteúdo das mensagens."""
    out: list[Any] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            for c in value.get("contacts") or []:
                out.append(c.get("wa_id"))
            for s in value.get("statuses") or []:
                out.append(s.get("recipient_id"))
            for m in (value.get("messages") or []) + (value.get("message_echoes") or []):
                out += [m.get("from"), m.get("to")]
    return out


# ---------------------------------------------------------------- fila e varredura


def _alert(session: Session, code: str, message_pt: str) -> None:
    from app.services.whatsapp.ingest import create_alert  # evita import circular

    create_alert(session, code=code, kind="technical", message_pt=message_pt)


def finish_payload(session: Session, event: RawEvent) -> None:
    """Chamado ao processar com sucesso, na mesma transação."""
    if event.payload is None:
        return
    if get_settings().RAW_EVENT_PAYLOAD_RETENTION_HOURS == 0:
        event.payload = None
        return
    if clean(session, json.loads(event.payload))[0] != "keep":
        event.payload = None


def _scrub_event(session: Session, event: RawEvent, now: datetime) -> bool:
    if event.payload is None:
        return False
    outcome, cleaned = clean(session, json.loads(event.payload))
    if outcome == "keep":
        return False
    if event.processed or outcome == "empty":
        event.payload = None
        if not event.processed:
            event.processed = True
            event.processed_at = now
    elif outcome == "redacted":
        new = json.dumps(cleaned, ensure_ascii=False)
        if cleaned == json.loads(event.payload):
            return False  # só restam remoções de contato em carência
        event.payload = new
    else:
        event.payload = None
        _alert(
            session,
            f"raw_event_unsafe:{event.id}",
            "Um evento do WhatsApp ainda não lido citava um contato bloqueado e foi descartado. "
            "Se faltar mensagem de outro contato, importe a conversa exportada.",
        )
    return True


def scrub_blocked(
    session_factory: Callable[[], Session],
    now: datetime | None = None,
    include_untried: bool = True,
) -> int:
    """Remove dos payloads guardados o que é de contatos bloqueados."""
    now = now or datetime.now(UTC)
    total, last_id = 0, 0
    while True:
        with session_factory() as session:
            query = select(RawEvent).where(RawEvent.payload.is_not(None), RawEvent.id > last_id)
            if not include_untried:
                query = query.where(or_(RawEvent.processed.is_(True), RawEvent.attempts > 0))
            rows = session.scalars(
                query.order_by(RawEvent.id).limit(_BATCH).with_for_update()
            ).all()
            if not rows:
                return total
            last_id = rows[-1].id
            total += sum(_scrub_event(session, e, now) for e in rows)
            session.commit()


def purge_raw_events(session_factory: Callable[[], Session], now: datetime | None = None) -> int:
    """Aplica os prazos, inclusive aos eventos já guardados. Devolve quantos esvaziou."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(hours=get_settings().RAW_EVENT_PAYLOAD_RETENTION_HOURS)
    total = 0
    done_at = func.coalesce(RawEvent.processed_at, RawEvent.received_at)
    with session_factory() as session:
        while True:
            rows = session.scalars(
                select(RawEvent)
                .where(
                    RawEvent.payload.is_not(None),
                    or_(
                        RawEvent.processed.is_(True) & (done_at <= cutoff),
                        RawEvent.processed.is_(False)
                        & (RawEvent.first_failed_at <= now - FAILED_CAP),
                    ),
                )
                .order_by(RawEvent.id)
                .limit(_BATCH)
                .with_for_update(skip_locked=True)
            ).all()
            for event in rows:
                event.payload = None
                if not event.processed:
                    event.next_attempt_at = None
                    _alert(
                        session,
                        f"raw_event_expired:{event.id}",
                        "Um evento do WhatsApp com falha passou de 72 h sem ser processado e o "
                        "conteúdo foi apagado. Se faltar mensagem, importe a conversa exportada.",
                    )
            session.commit()
            total += len(rows)
            if len(rows) < _BATCH:
                break
    total += scrub_blocked(session_factory, now, include_untried=False)
    if total:
        logger.info("eventos brutos: prazo aplicado", extra={"n_events": total})
    return total
