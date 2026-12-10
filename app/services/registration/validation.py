"""Validações locais do cadastro (sem IA): CPF, e-mail, CEP, UF, nome e telefone.

Cada `normalize_*` devolve o valor no formato do cadastro ou `None` se não servir.
O CPF é a exceção: com dígito verificador errado ele ainda é guardado como aviso
("CPF inválido informado"), mas nunca vai para o cadastro (`cpf_status`).
"""

from __future__ import annotations

import re
import unicodedata

UFS = frozenset({
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG", "PA",
    "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO",
})  # fmt: skip
_STATE_NAMES = {
    "acre": "AC", "alagoas": "AL", "amapa": "AP", "amazonas": "AM", "bahia": "BA",
    "ceara": "CE", "distrito federal": "DF", "espirito santo": "ES", "goias": "GO",
    "maranhao": "MA", "mato grosso": "MT", "mato grosso do sul": "MS",
    "minas gerais": "MG", "para": "PA", "paraiba": "PB", "parana": "PR",
    "pernambuco": "PE", "piaui": "PI", "rio de janeiro": "RJ",
    "rio grande do norte": "RN", "rio grande do sul": "RS", "rondonia": "RO",
    "roraima": "RR", "santa catarina": "SC", "sao paulo": "SP", "sergipe": "SE",
    "tocantins": "TO",
}  # fmt: skip
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
NAME_PARTICLES = frozenset({"da", "de", "do", "das", "dos", "e"})


def plain(value: str) -> str:
    """Minúsculas, sem acento e com espaços únicos (comparações)."""
    norm = unicodedata.normalize("NFKD", value)
    no_marks = "".join(c for c in norm if not unicodedata.combining(c))
    return " ".join(no_marks.casefold().split())


def digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def squash(value: str) -> str:
    return " ".join(value.split()).strip(" ,.;:-")


# ---------------------------------------------------------------- CPF


def cpf_checksum_ok(number: str) -> bool:
    if len(number) != 11 or not number.isdigit() or number == number[0] * 11:
        return False
    for size in (9, 10):
        total = sum(int(d) * w for d, w in zip(number[:size], range(size + 1, 1, -1), strict=True))
        if (total * 10) % 11 % 10 != int(number[size]):
            return False
    return True


def format_cpf(number: str) -> str:
    return f"{number[:3]}.{number[3:6]}.{number[6:9]}-{number[9:]}"


def cpf_status(value: str) -> tuple[str | None, bool]:
    """(CPF formatado, válido). 11 dígitos com verificador errado: (formatado, False).
    Outra quantidade de dígitos: (None, False) e o valor é descartado."""
    number = digits(value)
    if len(number) != 11:
        return None, False
    return format_cpf(number), cpf_checksum_ok(number)


# ---------------------------------------------------------------- demais campos


def normalize_email(value: str) -> str | None:
    email = value.strip().strip("<>.,;").lower()
    return email if EMAIL_RE.match(email) else None


def normalize_postal_code(value: str) -> str | None:
    number = digits(value)
    return f"{number[:5]}-{number[5:]}" if len(number) == 8 else None


def normalize_state(value: str) -> str | None:
    text = plain(value)
    if text.upper() in UFS:
        return text.upper()
    return _STATE_NAMES.get(text)


def normalize_name(value: str) -> str | None:
    """Nome completo: ao menos duas palavras, só letras, espaços, hífen e apóstrofo."""
    name = squash(value)
    words = [w for w in name.split() if w.casefold() not in NAME_PARTICLES]
    if len(words) < 2 or re.search(r"[^\w\s'-]|\d|_", name):
        return None
    return name


def normalize_free_text(value: str) -> str | None:
    text = squash(value)
    return text[:200] if text else None


def names_differ(a: str | None, b: str | None) -> bool:
    """O nome do documento difere do nome da agenda? Apelido contido no nome não conta."""
    if not a or not b:
        return False
    wa, wb = set(plain(a).split()) - NAME_PARTICLES, set(plain(b).split()) - NAME_PARTICLES
    return not (wa <= wb or wb <= wa)


def format_phone(value: str | None) -> str | None:
    """Telefone da associação (D29) no formato (51) 91111-0000."""
    number = digits(value or "")
    if number.startswith("55") and len(number) in (12, 13):
        number = number[2:]
    if len(number) == 11:
        return f"({number[:2]}) {number[2:7]}-{number[7:]}"
    if len(number) == 10:
        return f"({number[:2]}) {number[2:6]}-{number[6:]}"
    return None
