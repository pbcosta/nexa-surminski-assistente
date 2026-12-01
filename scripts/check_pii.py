#!/usr/bin/env python3
"""Procura dados pessoais com cara de reais (CPF, e-mail, telefone) no repositório.

Uso:
    python scripts/check_pii.py             # arquivos versionados (git ls-files)
    python scripts/check_pii.py a.py b.md   # só os arquivos indicados (pre-commit)

Regras:
- `tests/fixtures/` é ignorado (lá só entram dados FICTÍCIOS, revisados à mão).
- CPF: só acusa números com dígitos verificadores válidos e que não sejam
  sequências repetidas (000.000.000-00 etc.).
- E-mail: aceita domínios reservados para teste/documentação (RFC 2606/6761).
- Telefone: celular/fixo BR com DDD, com ou sem +55. Aceita números com
  sequências óbvias de exemplo (ex.: 99999-9999, 0000-0000, 1234-5678).
- Para liberar um falso positivo, ponha `pii-ok` num comentário na mesma linha
  ou acrescente o valor em ALLOWLIST com a justificativa.

Sai com código 1 se encontrar algo. A saída mostra o valor mascarado.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

IGNORED_PREFIXES = ("tests/fixtures/", ".git/", ".venv/")
IGNORED_SUFFIXES = (
    ".lock", ".xlsx", ".docx", ".pdf", ".png", ".jpg", ".jpeg", ".ogg", ".opus",
    ".mp3", ".mp4", ".zip", ".pyc", ".ico",
)  # fmt: skip

SAFE_EMAIL_DOMAINS = ("example.com", "example.org", "example.net")
SAFE_EMAIL_TLDS = (".test", ".example", ".invalid", ".localhost", ".local")

# Valores liberados explicitamente. Formato: valor normalizado -> justificativa.
ALLOWLIST: dict[str, str] = {
    "noreply@anthropic.com": "trailer de coautoria dos commits (Claude Code)",
}

INLINE_OK = "pii-ok"

CPF_RE = re.compile(r"(?<![\d.])\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?![\d-])")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(
    r"(?<![\w+])(?:\+?55[\s.-]?)?\(?([1-9]{2})\)?[\s.-]?(9?\d{4})[\s.-]?(\d{4})(?![\w-])"
)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str
    masked: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: possível {self.kind} real: {self.masked}"


def cpf_is_valid(digits: str) -> bool:
    if len(digits) != 11 or digits == digits[0] * 11:
        return False
    for size in (9, 10):
        total = sum(int(d) * w for d, w in zip(digits[:size], range(size + 1, 1, -1), strict=True))
        check = (total * 10) % 11 % 10
        if check != int(digits[size]):
            return False
    return True


def email_is_safe(email: str) -> bool:
    domain = email.rsplit("@", 1)[1].lower()
    return (
        email.lower() in ALLOWLIST
        or domain in SAFE_EMAIL_DOMAINS
        or domain.endswith(tuple("." + d for d in SAFE_EMAIL_DOMAINS))
        or domain.endswith(SAFE_EMAIL_TLDS)
    )


def phone_is_placeholder(local: str, last: str) -> bool:
    digits = local + last
    core = digits[-8:]
    return (
        len(set(core)) <= 2  # 9999-9999, 0000-0000, 9000-0000...
        or core in ("12345678", "87654321")
        or core.startswith(("0000", "1234"))
        or core.endswith("0000")
    )


def _mask(value: str) -> str:
    keep = 2
    return value[:keep] + "*" * max(len(value) - 2 * keep, 0) + value[-keep:]


def scan_text(text: str, path: str = "<texto>") -> Iterator[Finding]:
    for lineno, line in enumerate(text.splitlines(), start=1):
        if INLINE_OK in line:
            continue
        for m in EMAIL_RE.finditer(line):
            if not email_is_safe(m.group()):
                yield Finding(path, lineno, "e-mail", _mask(m.group()))
        for m in CPF_RE.finditer(line):
            digits = re.sub(r"\D", "", m.group())
            if digits not in ALLOWLIST and cpf_is_valid(digits):
                yield Finding(path, lineno, "CPF", _mask(m.group()))
        for m in PHONE_RE.finditer(line):
            raw = m.group()
            digits = re.sub(r"\D", "", raw)
            # 11 dígitos sem separador costuma ser CPF (já tratado acima).
            if re.fullmatch(r"\d{11}", raw) and cpf_is_valid(digits):
                continue
            if digits in ALLOWLIST or phone_is_placeholder(m.group(2), m.group(3)):
                continue
            yield Finding(path, lineno, "telefone", _mask(raw))


def is_ignored(rel_path: str) -> bool:
    return rel_path.startswith(IGNORED_PREFIXES) or rel_path.lower().endswith(IGNORED_SUFFIXES)


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout
    return [p for p in out.decode().split("\0") if p]


def scan_files(paths: Iterable[str]) -> list[Finding]:
    findings: list[Finding] = []
    for p in paths:
        path = Path(p)
        rel = path.resolve().relative_to(ROOT).as_posix() if path.is_absolute() else p
        if is_ignored(rel):
            continue
        full = ROOT / rel
        if not full.is_file():
            continue
        try:
            text = full.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binário: fora do escopo deste verificador
        findings.extend(scan_text(text, rel))
    return findings


def main(argv: list[str]) -> int:
    findings = scan_files(argv or tracked_files())
    for f in findings:
        print(f, file=sys.stderr)
    if findings:
        print(
            f"\n{len(findings)} possível(is) dado(s) pessoal(is). Use apenas dados fictícios "
            "(ver docstring de scripts/check_pii.py).",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
