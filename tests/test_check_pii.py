"""Testes do verificador de PII. Os valores abaixo são FICTÍCIOS e gerados só para testar."""

from scripts import check_pii

# Montados em tempo de execução para este arquivo não disparar o próprio verificador.
CPF_VALIDO = "529.982." + "247-25"  # CPF de exemplo amplamente usado em documentação
EMAIL_REAL = "fulana" + "@gmail.com"
CELULAR = "(51) 9" + "8123-4567"


def _kinds(text: str) -> list[str]:
    return [f.kind for f in check_pii.scan_text(text)]


def test_cpf_valido_e_detectado():
    assert _kinds(f"cpf: {CPF_VALIDO}") == ["CPF"]
    assert _kinds("cpf: " + CPF_VALIDO.replace(".", "").replace("-", "")) == ["CPF"]


def test_cpf_com_digito_invalido_ou_repetido_e_ignorado():
    assert _kinds("cpf: 529.982.247-26") == []
    assert _kinds("cpf: 111.111.111-11") == []
    assert _kinds("cpf: 000.000.000-00") == []


def test_email_real_e_detectado_e_dominios_de_teste_aceitos():
    assert _kinds(f"contato {EMAIL_REAL}") == ["e-mail"]
    assert _kinds("a@example.com b@sub.example.org c@cliente.test d@x.invalid") == []


def test_telefone_detectado_e_placeholders_aceitos():
    assert _kinds(f"tel {CELULAR}") == ["telefone"]
    assert _kinds("tel +55 51 " + "98123-4567") == ["telefone"]
    assert _kinds("tel (51) 99999-9999 ou (11) 1234-5678 ou 51 90000-0000") == []


def test_marcador_inline_libera_linha():
    assert _kinds(f"{EMAIL_REAL}  # pii-ok: e-mail público do suporte") == []


def test_saida_mascarada_nao_repete_o_valor():
    finding = next(check_pii.scan_text(f"x {EMAIL_REAL}", "arq.py"))
    assert EMAIL_REAL not in str(finding)
    assert str(finding).startswith("arq.py:1:")


def test_fixtures_sao_ignoradas_e_outros_arquivos_nao(tmp_path, monkeypatch):
    monkeypatch.setattr(check_pii, "ROOT", tmp_path)
    (tmp_path / "tests" / "fixtures").mkdir(parents=True)
    (tmp_path / "tests" / "fixtures" / "conversa.json").write_text(f'"{EMAIL_REAL}"')
    (tmp_path / "app.py").write_text(f'EMAIL = "{EMAIL_REAL}"\n')
    findings = check_pii.scan_files(["tests/fixtures/conversa.json", "app.py"])
    assert [f.path for f in findings] == ["app.py"]
    assert check_pii.main(["tests/fixtures/conversa.json"]) == 0


def test_main_retorna_1_quando_encontra(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(check_pii, "ROOT", tmp_path)
    (tmp_path / "notas.md").write_text(f"ligar para {CELULAR}\n")
    assert check_pii.main(["notas.md"]) == 1
    assert CELULAR not in capsys.readouterr().err


def test_repositorio_atual_esta_limpo():
    assert check_pii.main([]) == 0
