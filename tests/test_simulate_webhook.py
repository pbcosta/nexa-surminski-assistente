"""Simulador fictício: fixtures sincronizadas e dados claramente inventados."""

import json
from pathlib import Path

from scripts.check_pii import cpf_is_valid, scan_files
from scripts.simulate_webhook import DEFAULT_OUT, auth_headers, fake_cpf, main, scenarios

FIXTURES = Path(__file__).parent / "fixtures" / "webhooks"


def test_fixtures_versionadas_iguais_ao_simulador():
    sc = scenarios()
    files = {p.stem for p in FIXTURES.glob("*.json")}
    assert files == set(sc), "rode: python scripts/simulate_webhook.py write"
    for name, payload in sc.items():
        assert json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8")) == payload


def test_cpf_ficticio_valido_e_deterministico():
    a, b = fake_cpf(1), fake_cpf(2)
    assert a == fake_cpf(1) and a != b
    assert cpf_is_valid(a.replace(".", "").replace("-", ""))


def test_cobre_todos_os_campos_e_tipos():
    fields, types = set(), set()
    for payload in scenarios().values():
        for change in payload["entry"][0]["changes"]:
            fields.add(change["field"])
            value = change["value"]
            for key in ("messages", "message_echoes"):
                types |= {m["type"] for m in value.get(key, [])}
    assert fields == {"messages", "smb_message_echoes", "history", "smb_app_state_sync"}
    assert {"text", "audio", "image", "document", "video", "location", "contacts",
            "reaction", "edit", "revoke"} <= types  # fmt: skip


def test_script_sem_pii_literal():
    assert scan_files(["scripts/simulate_webhook.py"]) == []


def test_cabecalhos_por_modo():
    assert auth_headers(b"{}", "meta_direct", "s")["X-Hub-Signature-256"].startswith("sha256=")
    assert auth_headers(b"{}", "360dialog", "s") == {"X-Webhook-Secret": "s"}


def test_write_em_diretorio_temporario(tmp_path, capsys):
    assert main(["write", "--out", str(tmp_path)]) == 0
    assert len(list(tmp_path.glob("*.json"))) == len(scenarios())
    assert FIXTURES.resolve() == DEFAULT_OUT
