"""Prova que o logging não vaza dados pessoais nem segredos. Dados FICTÍCIOS."""

import io
import json
import logging

import pytest

from app.core.logging import JSONFormatter, PIIMaskingFilter, mask_text

# Montados em tempo de execução para não dispararem o scripts/check_pii.py.
CPF = "123.456." + "789-09"  # CPF fictício de exemplo, com dígitos válidos
CPF_SEM_PONTOS = CPF.replace(".", "").replace("-", "")
EMAIL = "cliente.ficticia" + "@exemplo.com.br"
CELULAR = "(51) 9" + "8765-4321"
CELULAR_E164 = "+55519" + "87654321"
WA_ID = CELULAR_E164.lstrip("+")
CORPO = "Meu pai ganha cinco mil por mês e mora na Rua Fictícia, 100"
TOKEN_GOOGLE = "ya29.a0AfH6SMBficticio_ABC-123"
REFRESH_GOOGLE = "1//0gFicticioRefreshToken-abc"
TOKEN_META = "EAAGficticioTokenDaMeta1234567890"
SEGREDOS = [CPF, CPF_SEM_PONTOS, EMAIL, CELULAR, CELULAR_E164, CORPO, TOKEN_GOOGLE,
            REFRESH_GOOGLE, TOKEN_META, "98765-4321", "cliente.ficticia"]  # fmt: skip


@pytest.fixture
def capture():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(PIIMaskingFilter())
    handler.setFormatter(JSONFormatter())
    logger = logging.getLogger("tests.pii")
    logger.handlers[:] = [handler]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)

    def read() -> list[dict]:
        return [json.loads(line) for line in stream.getvalue().splitlines()]

    yield logger, read, stream
    logger.handlers[:] = []


def _assert_sem_segredos(raw: str):
    for s in SEGREDOS:
        assert s not in raw, f"vazou: {s!r}"


def test_mascara_pii_na_mensagem(capture):
    logger, read, stream = capture
    logger.info(f"cliente {EMAIL} cpf {CPF} / {CPF_SEM_PONTOS} tel {CELULAR} e {CELULAR_E164}")
    _assert_sem_segredos(stream.getvalue())
    msg = read()[0]["msg"]
    assert "[EMAIL]" in msg and "[CPF]" in msg and "[TELEFONE]" in msg


def test_mascara_pii_em_args(capture):
    logger, _, stream = capture
    logger.warning("contato %s com cpf %s", EMAIL, CPF)
    _assert_sem_segredos(stream.getvalue())


def test_campos_sensiveis_em_extra_sao_removidos(capture):
    logger, read, stream = capture
    logger.info(
        "mensagem recebida",
        extra={
            "text": CORPO,
            "cpf": CPF,
            "email": EMAIL,
            "phone": CELULAR,
            "wa_id": WA_ID,
            "address": "Rua Fictícia, 100",
            "refresh_token": REFRESH_GOOGLE,
            "message_id": "123456789012",
            "raw_event_id": 42,
        },
    )
    _assert_sem_segredos(stream.getvalue())
    rec = read()[0]
    for k in ("text", "cpf", "email", "phone", "wa_id", "address", "refresh_token"):
        assert rec[k] == "[REDACTED]"
    # IDs técnicos continuam legíveis
    assert rec["message_id"] == "123456789012"
    assert rec["raw_event_id"] == 42


def test_mascara_estruturas_aninhadas(capture):
    logger, _, stream = capture
    logger.info(
        "evento",
        extra={"meta": {"contacts": [{"profile": {"name": "Fulana"}, "wa_id": WA_ID}],
                        "obs": f"tel {CELULAR}"}},
    )  # fmt: skip
    _assert_sem_segredos(stream.getvalue())
    assert "Fulana" not in stream.getvalue()


def test_mascara_tokens_oauth_e_bearer(capture):
    logger, _, stream = capture
    logger.info(f"Authorization: Bearer {TOKEN_META}")
    logger.info(f"google access {TOKEN_GOOGLE} refresh {REFRESH_GOOGLE}")
    logger.info("GET /webhook?hub.mode=subscribe&hub.verify_token=segredo-ficticio&hub.challenge=1")
    raw = stream.getvalue()
    _assert_sem_segredos(raw)
    assert "segredo-ficticio" not in raw
    assert "hub.verify_token=[REDACTED]" in raw


def test_excecao_com_conteudo_e_mascarada(capture):
    logger, read, stream = capture
    try:
        raise ValueError(f"falha ao processar {EMAIL} {CPF}")
    except ValueError:
        logger.exception("erro no processamento")
    _assert_sem_segredos(stream.getvalue())
    assert "ValueError" in read()[0]["exc"]


def test_saida_e_json_com_campos_basicos(capture):
    logger, read, _ = capture
    logger.info("ok", extra={"interval_minutes": 15})
    rec = read()[0]
    assert {"ts", "level", "logger", "msg"} <= rec.keys()
    assert rec["level"] == "INFO" and rec["interval_minutes"] == 15


def test_mask_text_preserva_texto_tecnico():
    assert mask_text("job heartbeat concluído em 120 ms") == "job heartbeat concluído em 120 ms"


def test_log_de_acesso_do_uvicorn_sem_query_string():
    segredo = "segredoficticio" * 3
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "POST", f"/webhooks/whatsapp?token={segredo}", "1.1", 200), None,
    )  # fmt: skip
    PIIMaskingFilter().filter(record)
    assert segredo not in record.getMessage()
    assert "/webhooks/whatsapp" in record.getMessage()


def test_parametro_token_mascarado_em_qualquer_log():
    assert "abc123" not in mask_text("url=/x?token=abc123&y=1")
