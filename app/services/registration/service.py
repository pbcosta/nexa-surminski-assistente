"""Extração incremental do cadastro (etapa 06, D47 a D50).

Roda logo após cada importação (passo `registration` da cadeia, 05b) e na varredura
periódica. Só para contatos visíveis (`visible_contact()`: cliente ou lead, fora da
lista de exclusão).

- Lê só o que é novo: mensagens digitadas acima da marca d'água do cadastro e textos
  de mídia (transcrição, documento) ainda não lidos (`Media.registration_read_at`).
- Filtro local (D48): texto digitado só vai à IA se o bloco tiver algum sinal de dado
  cadastral (dígitos, "@", rua, CEP, "meu nome"...), com algumas mensagens vizinhas
  de contexto. Transcrições e documentos vão sempre.
- Teto de chamadas por contato e por rodada (REGISTRATION_MAX_CALLS_PER_RUN): o
  restante fica para a varredura seguinte, sem perder nada (a marca d'água para antes).
- A IA é chamada sem trava. Ao gravar, o contato é travado e relido; se deixou de ser
  visível, nada é gravado.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import anthropic
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.models import (
    Client,
    Contact,
    Media,
    MediaStatus,
    Message,
    MessageDirection,
)
from app.services.llm.client import LLMConfigError, LLMRefusalError
from app.services.media.policy import is_processable, visible_contact
from app.services.registration import records
from app.services.registration.extractor import Candidate, Unit, extract
from app.services.registration.validation import plain
from app.services.whatsapp.ingest import create_alert, lock_contact_messages

logger = logging.getLogger(__name__)
SessionFactory = Callable[[], Session]

# Sinal de possível dado cadastral num texto digitado (comparado sem acentos).
SIGNALS = re.compile(
    r"\d{5,}|\d{3}[.\s]\d{3}|@"
    r"|\b(?:rua|r\.|av\.?|avenida|travessa|tv\.?|estrada|rodovia|alameda|praca|beco"
    r"|bairro|cep|cpf|rg|cnh|identidade|endereco|moro|morando|mudei|residencia|resido"
    r"|ap|apto|apartamento|bloco|casa|fundos|condominio|email|e-mail|nome|chamo"
    r"|cidade|municipio|estado|numero|n[oº°]|km|lote|quadra)\b"
)


def has_signal(text: str) -> bool:
    return bool(SIGNALS.search(plain(text)))


@dataclass
class ExtractReport:
    contacts: int = 0
    calls: int = 0
    suggestions: int = 0
    invalid: int = 0
    deferred: int = 0
    retried: int = 0
    failed: int = 0
    outcomes: dict[str, int] = field(default_factory=dict)


@dataclass
class _Plan:
    chunks: list[list[Unit]]
    # Marca d'água depois de cada bloco (só avança até onde tudo foi lido).
    marks: list[int]
    final_mark: int


# ---------------------------------------------------------------- leitura


def _text_units(session: Session, contact_id: int, mark: int) -> list[Unit]:
    rows = session.scalars(
        select(Message)
        .where(
            Message.contact_id == contact_id,
            Message.id > mark,
            Message.text.is_not(None),
            Message.deleted_at.is_(None),
        )
        .order_by(Message.id)
    ).all()
    return [
        Unit(
            uid=f"t{m.id}",
            message_id=m.id,
            media_id=None,
            sent_at=m.sent_at,
            author="escritorio" if m.direction == MessageDirection.OUT else "contato",
            source="text",
            text=m.text or "",
        )
        for m in rows
        if (m.text or "").strip()
    ]


def _media_units(session: Session, contact_id: int) -> list[Unit]:
    rows = session.execute(
        select(Media, Message)
        .join(Message, Media.message_id == Message.id)
        .where(
            Message.contact_id == contact_id,
            Message.deleted_at.is_(None),
            Media.status == MediaStatus.PROCESSED,
            Media.extracted_text.is_not(None),
            Media.registration_read_at.is_(None),
        )
        .order_by(Message.id, Media.id)
    ).all()
    units = []
    for media, msg in rows:
        if not (media.extracted_text or "").strip():
            continue
        audio = msg.type in ("audio", "voice") or (media.mime_type or "").startswith("audio/")
        units.append(
            Unit(
                uid=f"d{media.id}",
                message_id=msg.id,
                media_id=media.id,
                sent_at=msg.sent_at,
                author="escritorio" if msg.direction == MessageDirection.OUT else "contato",
                source="audio" if audio else "document",
                text=media.extracted_text or "",
                doc_type=None if audio else media.doc_description,
            )
        )
    return units


def select_units(texts: list[Unit], window: int) -> list[Unit]:
    """Textos com sinal e seus vizinhos (o endereço costuma vir picado)."""
    keep: set[int] = set()
    for i, unit in enumerate(texts):
        if has_signal(unit.text):
            keep.update(range(max(0, i - window), min(len(texts), i + window + 1)))
    return [u for i, u in enumerate(texts) if i in keep]


def plan(texts: list[Unit], media: list[Unit], last_message_id: int, mark: int) -> _Plan:
    s = get_settings()
    chosen = sorted(
        [*select_units(texts, s.REGISTRATION_CONTEXT_MESSAGES), *media],
        key=lambda u: (u.message_id, u.uid),
    )
    chunks: list[list[Unit]] = []
    size = 0
    for unit in chosen:
        if chunks and size + len(unit.text) <= s.REGISTRATION_CHUNK_MAX_CHARS:
            chunks[-1].append(unit)
            size += len(unit.text)
        else:
            chunks.append([unit])
            size = len(unit.text)
    final_mark = max(last_message_id, mark)
    marks = []
    for i in range(len(chunks)):
        later = [u.message_id for c in chunks[i + 1 :] for u in c if u.source == "text"]
        marks.append(min(later) - 1 if later else final_mark)
    return _Plan(chunks, marks, final_mark)


# ---------------------------------------------------------------- gravação


def _locked_visible(session: Session, contact_id: int) -> Contact | None:
    lock_contact_messages(session, contact_id)
    contact = session.get(Contact, contact_id, with_for_update=True)
    if contact is None or contact.content_purged_at or not is_processable(contact):
        return None
    return contact


def _apply(
    factory: SessionFactory,
    contact_id: int,
    chunk: list[Unit],
    candidates: list[Candidate],
    new_mark: int,
    now: datetime,
    report: ExtractReport,
) -> bool:
    with factory() as session:
        contact = _locked_visible(session, contact_id)
        if contact is None:
            session.rollback()
            return False
        client = records.ensure_client(session, contact)
        alive_messages = set(
            session.scalars(
                select(Message.id).where(Message.id.in_({u.message_id for u in chunk}))
            ).all()
        )
        for cand in candidates:
            if cand.unit.message_id not in alive_messages:
                continue  # removida por "Desfazer" enquanto a IA respondia
            outcome = records.record_candidate(session, client, contact, cand)
            report.outcomes[outcome] = report.outcomes.get(outcome, 0) + 1
            report.suggestions += int(outcome == "new")
            report.invalid += int(outcome == "invalid")
        media_ids = [u.media_id for u in chunk if u.media_id is not None]
        if media_ids:
            for media in session.scalars(select(Media).where(Media.id.in_(media_ids))).all():
                media.registration_read_at = now
        client.extracted_up_to_message_id = max(client.extracted_up_to_message_id, new_mark)
        client.extract_attempts = 0
        client.extract_next_attempt_at = None
        records.sync(session, client, contact)
        session.commit()
        return True


def _register_failure(
    factory: SessionFactory, contact_id: int, exc: Exception, now: datetime
) -> bool:
    """True: tentativas esgotadas (o bloco é pulado). False: tenta de novo depois."""
    with factory() as session:
        client = session.scalar(
            select(Client).where(Client.contact_id == contact_id).with_for_update()
        )
        if client is None:
            return False
        client.extract_attempts += 1
        exhausted = client.extract_attempts >= get_settings().REGISTRATION_MAX_ATTEMPTS
        if exhausted:
            client.extract_attempts = 0
            client.extract_next_attempt_at = None
            create_alert(
                session,
                code=f"registration_failed:{contact_id}",
                kind="technical",
                message_pt=(
                    "Parte de uma conversa não pôde ser lida para o cadastro. Os dados "
                    "podem ser preenchidos à mão na ficha do cliente."
                ),
            )
        else:
            client.extract_next_attempt_at = now + timedelta(minutes=2**client.extract_attempts)
        session.commit()
    logger.warning(
        "cadastro: falha na extração",
        extra={
            "contact_id": contact_id,
            "error_type": type(exc).__name__,
            "exhausted": exhausted,
        },
    )
    return exhausted


def extract_for_contact(
    factory: SessionFactory,
    contact_id: int,
    now: datetime | None = None,
    client: anthropic.Anthropic | None = None,
    report: ExtractReport | None = None,
) -> ExtractReport:
    now = now or datetime.now(UTC)
    report = report or ExtractReport()
    s = get_settings()
    with factory() as session:
        contact = _locked_visible(session, contact_id)
        if contact is None:
            session.rollback()
            return report
        reg = records.ensure_client(session, contact)
        records.sync(session, reg, contact)
        session.commit()
        if reg.extract_next_attempt_at and reg.extract_next_attempt_at > now:
            return report
        mark = reg.extracted_up_to_message_id
        texts = _text_units(session, contact_id, mark)
        media = _media_units(session, contact_id)
        last_id = (
            session.scalar(select(func.max(Message.id)).where(Message.contact_id == contact_id))
            or 0
        )
    report.contacts += 1
    work = plan(texts, media, last_id, mark)
    if not work.chunks:
        _apply(factory, contact_id, [], [], work.final_mark, now, report)
        return report
    for calls, (chunk, new_mark) in enumerate(zip(work.chunks, work.marks, strict=True)):
        if calls >= s.REGISTRATION_MAX_CALLS_PER_RUN:
            report.deferred += 1
            logger.info(
                "cadastro: teto de chamadas; o resto fica para a varredura",
                extra={"contact_id": contact_id},
            )
            break
        report.calls += 1
        try:
            candidates = extract(chunk, factory, client)
        except LLMConfigError:
            raise
        except LLMRefusalError:
            candidates = []  # recusa não muda numa nova tentativa
        except Exception as exc:
            if not _register_failure(factory, contact_id, exc, now):
                report.retried += 1
                break
            report.failed += 1
            candidates = []
        if not _apply(factory, contact_id, chunk, candidates, new_mark, now, report):
            break  # deixou de ser cliente/lead (ou foi bloqueado) no meio
    return report


# ---------------------------------------------------------------- varredura


def _queue(session: Session, now: datetime, limit: int) -> list[int]:
    new_messages = exists().where(
        Message.contact_id == Contact.id,
        Message.id > func.coalesce(Client.extracted_up_to_message_id, 0),
        Message.text.is_not(None),
        Message.deleted_at.is_(None),
    )
    unread_media = (
        select(Media.id)
        .join(Message, Media.message_id == Message.id)
        .where(
            Message.contact_id == Contact.id,
            Media.status == MediaStatus.PROCESSED,
            Media.extracted_text.is_not(None),
            Media.registration_read_at.is_(None),
        )
        .exists()
    )
    return list(
        session.scalars(
            select(Contact.id)
            .outerjoin(Client, Client.contact_id == Contact.id)
            .where(
                visible_contact(),
                Contact.content_purged_at.is_(None),
                or_(
                    Client.extract_next_attempt_at.is_(None),
                    Client.extract_next_attempt_at <= now,
                ),
                or_(Client.id.is_(None), new_messages, unread_media),
            )
            .order_by(Contact.id)
            .limit(limit)
        ).all()
    )


def extract_pending(
    factory: SessionFactory,
    now: datetime | None = None,
    client: anthropic.Anthropic | None = None,
) -> ExtractReport:
    """Varredura periódica: rede de segurança da cadeia pós-importação."""
    now = now or datetime.now(UTC)
    report = ExtractReport()
    with factory() as session:
        ids = _queue(session, now, get_settings().REGISTRATION_BATCH)
    for contact_id in ids:
        try:
            extract_for_contact(factory, contact_id, now, client, report)
        except LLMConfigError:
            logger.error("cadastro suspenso: chave de API ausente")
            break
        except Exception as exc:
            logger.error(
                "cadastro: contato falhou; nova tentativa no próximo ciclo",
                extra={"contact_id": contact_id, "error_type": type(exc).__name__},
            )
    return report
