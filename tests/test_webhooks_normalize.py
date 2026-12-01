"""Normalizador de webhooks (função pura, sem banco). Somente dados FICTÍCIOS."""

import json
from pathlib import Path

import pytest

from app.domain.models import MessageDirection, MessageOrigin
from app.services.whatsapp.normalize import (
    Alert,
    ContactNameSync,
    HistoryMediaUpdate,
    HistoryProgress,
    MessageEdit,
    MessageRevoke,
    MessageUpsert,
    normalize,
)

FIXTURES = Path(__file__).parent / "fixtures" / "webhooks"
CLIENTE_FAM = "5551911110000"
CLIENTE_TRA = "5551933330000"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def only(items, cls):
    return [i for i in items if isinstance(i, cls)]


def test_texto_recebido():
    res = normalize(load("messages_text_familia"))
    [msg] = res.items
    assert isinstance(msg, MessageUpsert)
    assert msg.wa_id == CLIENTE_FAM
    assert msg.direction == MessageDirection.IN
    assert msg.origin == MessageOrigin.API
    assert msg.type == "text"
    assert "pensão" in msg.text
    assert msg.profile_name == "Fulana de Teste"
    assert msg.media is None
    assert msg.sent_at.tzinfo is not None


def test_audio_tem_midia_sem_texto():
    [msg] = normalize(load("messages_audio_familia")).items
    assert msg.type == "audio" and msg.text is None
    assert msg.media.wa_media_id == "MEDIA_FICTICIA_AUDIO_FAM"
    assert msg.media.mime_type.startswith("audio/ogg")
    assert msg.media.available


def test_documento_pdf_com_legenda_e_nome():
    [msg] = normalize(load("messages_document_sucessoes")).items
    assert msg.type == "document"
    assert msg.media.mime_type == "application/pdf"
    assert msg.media.filename == "certidao_obito_ficticia.pdf"
    assert msg.text == msg.media.caption


def test_foto_de_documento():
    [msg] = normalize(load("messages_image_trabalhista")).items
    assert msg.type == "image" and msg.media.sha256
    assert "CTPS" in msg.text


def test_localizacao_contatos_reacao_video():
    items = normalize(load("messages_varios_sucessoes")).items
    by_type = {i.type: i for i in items}
    assert by_type["location"].text.startswith("[Localização] Imóvel do inventário")
    assert "-29.9" in by_type["location"].text
    assert by_type["contacts"].text == "[Contato compartilhado] Irmão Fictício Exemplo"
    assert by_type["reaction"].text == "[Reação 🙏]"
    assert by_type["video"].media.wa_media_id == "MEDIA_FICTICIA_VIDEO_SUC"


def test_reacao_removida():
    payload = load("messages_varios_sucessoes")
    msgs = payload["entry"][0]["changes"][0]["value"]["messages"]
    payload["entry"][0]["changes"][0]["value"]["messages"] = [
        {**m, "reaction": {"message_id": "x", "emoji": ""}} for m in msgs if m["type"] == "reaction"
    ]
    [msg] = normalize(payload).items
    assert msg.text == "[Reação removida]"


def test_tipo_desconhecido_nao_quebra():
    payload = load("messages_text_familia")
    value = payload["entry"][0]["changes"][0]["value"]
    value["messages"] = [{"from": CLIENTE_FAM, "id": "wamid.X", "timestamp": "1", "type": "zzz"}]
    [msg] = normalize(payload).items
    assert msg.type == "zzz" and msg.text is None and msg.media is None


def test_edicao_recebida():
    [edit] = normalize(load("messages_edit_familia")).items
    assert isinstance(edit, MessageEdit)
    assert edit.original_wamid == "wamid.FICTICIO.fam1"
    assert "R$ 5.000" in edit.new_text


def test_remocao_recebida():
    [rev] = normalize(load("messages_revoke_familia_2")).items
    assert isinstance(rev, MessageRevoke)
    assert rev.original_wamid == "wamid.FICTICIO.fam3"


def test_echo_da_advogada():
    [msg] = normalize(load("echo_text_trabalhista")).items
    assert msg.wa_id == CLIENTE_TRA  # o contato é o destinatário
    assert msg.direction == MessageDirection.OUT
    assert msg.origin == MessageOrigin.APP_ECHO


def test_echo_edicao_e_remocao():
    [edit] = normalize(load("echo_edit_trabalhista")).items
    assert isinstance(edit, MessageEdit) and "holerites" in edit.new_text
    [rev] = normalize(load("echo_revoke_trabalhista")).items
    assert isinstance(rev, MessageRevoke) and rev.wa_id == CLIENTE_TRA


def test_historico_lote_com_progresso_e_direcao():
    items = normalize(load("history_phase0_chunk1")).items
    msgs = only(items, MessageUpsert)
    assert [m.origin for m in msgs] == [MessageOrigin.HISTORY] * 2
    assert [m.direction for m in msgs] == [MessageDirection.IN, MessageDirection.OUT]
    assert all(m.wa_id == CLIENTE_FAM for m in msgs)
    [prog] = only(items, HistoryProgress)
    assert (prog.phase, prog.chunk_order, prog.progress, prog.message_count) == (0, 1, 20, 2)


def test_historico_midia_placeholder_fica_indisponivel():
    msgs = only(normalize(load("history_phase1_chunk1")).items, MessageUpsert)
    assert all(m.type == "media_placeholder" for m in msgs)
    assert all(m.media is not None and not m.media.available for m in msgs)


def test_historico_midia_posterior():
    [upd] = normalize(load("history_media_trabalhista")).items
    assert isinstance(upd, HistoryMediaUpdate)
    assert upd.message.wamid == "wamid.FICTICIO.h-tra2"
    assert upd.message.media.wa_media_id == "MEDIA_FICTICIA_IMG_HIST_TRA"
    assert upd.message.origin == MessageOrigin.HISTORY


def test_historico_recusado_gera_alerta():
    [alert] = normalize(load("history_declined")).items
    assert isinstance(alert, Alert)
    assert alert.code == "2593109" and alert.kind == "history_declined"
    assert "recusou" in alert.message_pt


def test_erro_generico_vira_alerta_tecnico():
    payload = load("statuses_only")
    payload["entry"][0]["changes"][0]["value"]["errors"] = [{"code": 131000}]
    [alert] = normalize(payload).items
    assert alert.code == "meta:131000" and alert.kind == "provider_error"


def test_agenda_add_edit_remove():
    adds = normalize(load("state_sync_add")).items
    assert all(isinstance(i, ContactNameSync) and i.action == "add" for i in adds)
    assert adds[0].saved_name == "Fulana de Teste (pensão)"
    [edit] = normalize(load("state_sync_edit")).items
    assert edit.action == "add" and edit.saved_name.endswith("(revisional)")
    [rem] = normalize(load("state_sync_remove")).items
    assert rem.action == "remove" and rem.saved_name is None


@pytest.mark.parametrize("variant", ["group_id", "context", "suffix"])
def test_grupos_sao_ignorados(variant):
    payload = load("group_message")
    msg = payload["entry"][0]["changes"][0]["value"]["messages"][0]
    msg.pop("group_id")
    if variant == "group_id":
        msg["group_id"] = "G1"
    elif variant == "context":
        msg["context"] = {"group_id": "G1"}
    else:
        msg["from"] = "120363000000000000@g.us"  # pii-ok: ID de grupo fictício
    res = normalize(payload)
    assert res.items == [] and res.ignored_group == 1


def test_status_e_campos_desconhecidos_sao_ignorados():
    assert normalize(load("statuses_only")).items == []
    res = normalize({"entry": [{"changes": [{"field": "account_update", "value": {}}]}]})
    assert res.items == [] and res.ignored_other == 1
    assert normalize({}).items == []


def test_contato_sem_telefone_usa_user_id():
    payload = load("messages_text_familia")
    value = payload["entry"][0]["changes"][0]["value"]
    value["messages"][0].pop("from")
    value["messages"][0]["from_user_id"] = "BR.FICTICIO123"
    [msg] = normalize(payload).items
    assert msg.wa_id == "user:BR.FICTICIO123"
