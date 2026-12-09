"""Integração com PostgreSQL: migração e cifra em repouso.

Usa um banco descartável `<DATABASE_URL>_test`, criado e apagado aqui, para nunca
tocar no banco de trabalho. Pulado se o Postgres não estiver acessível
(suba com `docker compose up -d db`).
"""

from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import hmac_digest
from app.domain.models import (
    Contact,
    Media,
    Message,
    MessageDirection,
    MessageOrigin,
    RawEvent,
)

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def test_db_url():
    base = make_url(get_settings().DATABASE_URL)
    test_url = base.set(database=f"{base.database}_test")
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{test_url.database}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{test_url.database}"'))
    except OperationalError:
        pytest.skip("PostgreSQL indisponível (docker compose up -d db)")
    yield test_url.render_as_string(hide_password=False)
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{test_url.database}" WITH (FORCE)'))
    admin.dispose()


def _alembic_cfg(url: str) -> Config:
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def engine(test_db_url):
    cfg = _alembic_cfg(test_db_url)
    command.upgrade(cfg, "head")
    eng = create_engine(test_db_url)
    yield eng
    eng.dispose()


def test_migracao_cria_tabelas_e_pgvector(engine):
    tables = set(inspect(engine).get_table_names())
    assert {"contacts", "messages", "media", "raw_events", "alembic_version"} <= tables
    assert "usage_logs" in tables
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1 FROM pg_extension WHERE extname='vector'")).scalar()
        status = conn.execute(text("SELECT unnest(enum_range(NULL::media_status))::text")).all()
        assert {"awaiting_classification", "skipped"} <= {r[0] for r in status}


def test_downgrade_da_0003_preserva_midias(engine, test_db_url):
    cfg = _alembic_cfg(test_db_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO contacts (wa_id_hash, wa_id, classification, excluded) "
                "VALUES ('h-ficticio', 'x', 'unknown', false)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO messages (wamid, contact_id, direction, origin, type, sent_at) "
                "SELECT 'wamid.FICTICIO.mig', id, 'in', 'api', 'audio', now() FROM contacts"
            )
        )
        conn.execute(
            text(
                "INSERT INTO media (message_id, status) SELECT id, 'awaiting_classification' "
                "FROM messages"
            )
        )
    engine.dispose()
    command.downgrade(cfg, "0002")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status::text FROM media")).scalar() == "downloaded"
        assert "usage_logs" not in inspect(engine).get_table_names()
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE media, messages, contacts RESTART IDENTITY CASCADE"))


def test_conteudo_fica_cifrado_no_banco(engine):
    wa_id = "5551900000000"  # fictício
    corpo = "Mensagem fictícia sobre a renda do pai"
    with Session(engine) as s:
        contact = Contact(wa_id=wa_id, wa_id_hash=hmac_digest(wa_id), profile_name="Fulana Teste")
        raw = RawEvent(payload='{"ficticio": true}', payload_hash=hmac_digest('{"ficticio": true}'))
        s.add_all([contact, raw])
        s.flush()
        msg = Message(
            wamid="wamid.TESTE1",
            contact_id=contact.id,
            direction=MessageDirection.IN,
            origin=MessageOrigin.API,
            type="text",
            text=corpo,
            sent_at=datetime(2026, 1, 2, 10, 0, tzinfo=UTC),
            raw_event_id=raw.id,
        )
        s.add(msg)
        s.flush()
        s.add(Media(message_id=msg.id, mime_type="audio/ogg", storage_path="/data/media/x.enc"))
        s.commit()

    with engine.connect() as conn:
        row = conn.execute(text("SELECT text FROM messages WHERE wamid='wamid.TESTE1'")).one()
        assert corpo not in row.text and row.text.startswith("gAAAA")  # token Fernet
        crow = conn.execute(text("SELECT wa_id, profile_name FROM contacts")).one()
        assert wa_id not in crow.wa_id and "Fulana" not in crow.profile_name
        prow = conn.execute(text("SELECT payload FROM raw_events")).one()
        assert "ficticio" not in prow.payload

    with Session(engine) as s:
        found = s.scalar(select(Contact).where(Contact.wa_id_hash == hmac_digest(wa_id)))
        assert found is not None and found.wa_id == wa_id
        assert found.messages[0].text == corpo
        assert found.messages[0].media[0].storage_path == "/data/media/x.enc"


def test_raw_event_idempotente(engine):
    payload = '{"evento": "duplicado"}'
    with Session(engine) as s:
        s.add(RawEvent(payload=payload, payload_hash=hmac_digest(payload)))
        s.commit()
    with Session(engine) as s, pytest.raises(IntegrityError):
        s.add(RawEvent(payload=payload, payload_hash=hmac_digest(payload)))
        s.commit()


def test_downgrade_e_upgrade(engine, test_db_url):
    cfg = _alembic_cfg(test_db_url)
    engine.dispose()
    command.downgrade(cfg, "base")
    assert "contacts" not in inspect(engine).get_table_names()
    command.upgrade(cfg, "head")
    assert "contacts" in inspect(engine).get_table_names()


def test_migracao_0005_preserva_decisoes_e_volta(engine, test_db_url):
    cfg = _alembic_cfg(test_db_url)
    engine.dispose()
    command.downgrade(cfg, "0004")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO contacts (wa_id_hash, wa_id, classification, excluded) VALUES "
                "('a', 'x', 'lead', false), ('b', 'x', 'unknown', false)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO raw_events (source, payload, payload_hash, processed, attempts) "
                "VALUES ('webhook', 'p1', 'h1', true, 0), ('webhook', 'p2', 'h2', false, 2)"
            )
        )
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT classification_source::text, ever_client_or_lead FROM contacts "
                "ORDER BY wa_id_hash"
            )
        ).all()
        assert [tuple(r) for r in rows] == [("manual", True), (None, False)]
        rows = conn.execute(
            text("SELECT payload, first_failed_at FROM raw_events ORDER BY payload_hash")
        ).all()
        assert rows[0] == ("p1", None) and rows[1][1] is not None
        conn.execute(text("UPDATE contacts SET classification = 'uncertain' WHERE wa_id_hash='a'"))
        conn.execute(text("UPDATE contacts SET wa_id = NULL, excluded = true WHERE wa_id_hash='b'"))
    engine.dispose()
    with pytest.raises(RuntimeError):  # perderia o bloqueio
        command.downgrade(cfg, "0004")
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM contacts WHERE wa_id_hash = 'b'"))
        conn.execute(text("UPDATE raw_events SET payload = NULL WHERE payload_hash = 'h1'"))
    engine.dispose()
    command.downgrade(cfg, "0004")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT classification::text FROM contacts")).scalar() == "unknown"
        assert conn.execute(text("SELECT count(*) FROM raw_events")).scalar() == 1
    engine.dispose()
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE media, messages, contacts, raw_events CASCADE"))


def test_migracao_0006_cobertura_e_volta(engine, test_db_url):
    cfg = _alembic_cfg(test_db_url)
    engine.dispose()
    command.downgrade(cfg, "0005")
    with engine.begin() as conn:
        cid = conn.execute(
            text(
                "INSERT INTO contacts (wa_id_hash, wa_id, classification, excluded) "
                "VALUES ('m6', 'x', 'client', false) RETURNING id"
            )
        ).scalar()
        conn.execute(
            text(
                "INSERT INTO chat_imports (status, contact_id, export_format, message_count, "
                "media_count, first_at, last_at, finished_at) VALUES "
                "('done', :c, 'android', 1, 0, '2026-03-10 12:00+00', '2026-03-11 12:00+00', "
                "'2026-03-12 12:00+00')"
            ),
            {"c": cid},
        )
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        row = conn.execute(
            text("SELECT last_import_at, covered_until FROM contacts WHERE id = :c"), {"c": cid}
        ).one()
        assert row[0].day == 12 and row[1].day == 11
        assert conn.execute(text("SELECT processed_at FROM chat_imports")).scalar() is not None
        conn.execute(text("UPDATE chat_imports SET status = 'undone'"))
    engine.dispose()
    command.downgrade(cfg, "0005")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status::text FROM chat_imports")).scalar() == "cancelled"
    engine.dispose()
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE chat_imports, contacts CASCADE"))
