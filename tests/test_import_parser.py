from datetime import UTC, datetime

import pytest

from app.services.chat_import.contacts import phone_variants
from app.services.chat_import.errors import ImportRefusedError
from app.services.chat_import.parser import attachment_type, normalize_text, parse_chat
from tests.export_helpers import ANDROID, DRA, FONE, IOS, utc


def test_android():
    chat = parse_chat(ANDROID)
    assert chat.export_format == "android"
    assert chat.ignored_system == 1
    assert chat.authors == [FONE, DRA]
    m = chat.messages
    assert [x.kind for x in m] == [
        "text", "text", "text", "media", "omitted", "deleted", "text",
    ]  # fmt: skip
    assert m[0].text == "Bom dia\nsegunda linha"
    assert m[0].sent_at == utc(9, 1) and m[0].minute_only
    assert m[3].attachment == "PTT-20260310-WA0001.opus"
    assert m[6].text == "combinado"


def test_ios():
    chat = parse_chat(IOS)
    assert chat.export_format == "ios"
    assert chat.ignored_system == 1
    m = chat.messages
    assert [x.kind for x in m] == ["text", "text", "media", "omitted", "deleted", "text"]
    assert m[0].text == "Bom dia\nsegunda linha"
    assert m[0].sent_at == utc(9, 1, 10) and not m[0].minute_only
    assert m[2].attachment == "00000004-AUDIO-2026.opus"
    assert m[3].media_type == "image"
    assert m[5].text == "combinado"


def test_legendas():
    a = parse_chat("10/03/2026 09:00 - Ana: IMG-1.jpg (arquivo anexado)\nmeu RG\n")
    assert (a.messages[0].attachment, a.messages[0].text) == ("IMG-1.jpg", "meu RG")
    i = parse_chat("[10/03/2026, 09:00:00] Ana: meu RG \u200e<anexado: 1-PHOTO.jpg>\n")
    assert (i.messages[0].attachment, i.messages[0].text) == ("1-PHOTO.jpg", "meu RG")


@pytest.mark.parametrize(
    "linha",
    ["10/03/26, 09:01 - A: oi", "10/03/2026 9:01 - A: oi", "10/03/2026 9:01\u202fAM - A: oi"],
)
def test_variantes_de_data(linha):
    assert parse_chat(linha).messages[0].sent_at == utc(9, 1)


def test_doze_horas_e_horario_de_verao():
    assert parse_chat("10/03/2026 12:05 AM - A: x").messages[0].sent_at == utc(0, 5)
    # Janeiro de 2018: horário de verão, UTC-2.
    assert parse_chat("10/01/2018 09:00 - A: x").messages[0].sent_at == datetime(
        2018, 1, 10, 11, 0, tzinfo=UTC
    )


def test_texto_com_dois_pontos_e_url():
    m = parse_chat("10/03/2026 09:00 - Ana: prazo: veja https://exemplo.test/a").messages[0]
    assert m.author == "Ana"
    assert m.text == "prazo: veja https://exemplo.test/a"


@pytest.mark.parametrize(
    "texto",
    [
        "",
        "qualquer coisa",
        "03/25/2026 09:00 - Ana: formato americano",
        "10/03/2026 13:00 PM - Ana: hora inválida",
        "10/03/2026 09:00 - só sistema",
        "10/03/2026 09:00 - A: x\n10/03/2026 09:00 - B: x\n10/03/2026 09:00 - C: x",
        '10/03/2026 09:00 - Ana criou o grupo "Família"\n10/03/2026 09:00 - Ana: x',
    ],
)
def test_recusas(texto):
    with pytest.raises(ImportRefusedError):
        parse_chat(texto)


def test_erro_no_meio_nao_importa_parcial():
    with pytest.raises(ImportRefusedError):
        parse_chat("10/03/2026 09:00 - A: ok\n31/02/2026 09:00 - A: data impossível")


def test_normalizacao_e_tipo():
    assert normalize_text(" \u200eOi,\n  Tudo\u00a0BEM ") == "oi, tudo bem"
    assert attachment_type("x.OPUS") == ("audio", "audio/ogg")
    assert attachment_type("x.docx")[0] == "document"


def test_variantes_de_telefone():
    assert set(phone_variants("+55 51 91111-0000")) == {"5551911110000", "555111110000"}
    assert phone_variants("(51) 91111-0000")[0] == "5551911110000"
    assert phone_variants("555133330000") == ["555133330000"]  # fixo não ganha o 9
    assert set(phone_variants("+55 51 9111-0000")) == {"555191110000", "5551991110000"}
    assert phone_variants("Ana Exemplo") == []
    assert phone_variants("+1 202 555 0000") == ["12025550000"]  # pii-ok (fictício)
