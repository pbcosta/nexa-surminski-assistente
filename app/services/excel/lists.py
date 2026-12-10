"""Listas da aba `Listas` do template `Clientes_Surminski_Advocacia.xlsx`.

Área, categoria e status sugeridos pela IA precisam ser EXATAMENTE os valores dessas
listas (prompt da etapa 07). Lemos os nomes definidos do próprio arquivo (`lst_Area`,
`lst_Categoria`, `lst_Status`...) em vez de copiar os valores para o código: se a
advogada pedir uma opção nova, basta a NEXA ampliar o intervalo no template.

Só biblioteca padrão (zip + XML): o arquivo é do escritório, versionado no repositório,
e não muda em execução. Por isso o parser padrão basta (`noqa: S314`): nunca lemos por
aqui um .xlsx enviado por terceiros.
"""

from __future__ import annotations

import re
import zipfile
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree as ET

TEMPLATE = Path(__file__).resolve().parents[3] / "templates" / "Clientes_Surminski_Advocacia.xlsx"
_NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}
_RANGE = re.compile(
    r"^'?(?P<sheet>[^'!]+)'?!\$(?P<col>[A-Z]+)\$(?P<first>\d+):\$[A-Z]+\$(?P<last>\d+)$"
)


def _xml(data: bytes) -> ET.Element:
    return ET.fromstring(data)  # noqa: S314 (template do repositório, ver acima)


class TemplateListError(RuntimeError):
    """Template sem a lista esperada."""


def _sheet_paths(z: zipfile.ZipFile) -> dict[str, str]:
    book = _xml(z.read("xl/workbook.xml"))
    rels = _xml(z.read("xl/_rels/workbook.xml.rels"))
    targets = {r.get("Id"): r.get("Target", "") for r in rels.findall("rel:Relationship", _NS)}
    out = {}
    for sheet in book.findall("m:sheets/m:sheet", _NS):
        target = targets[sheet.get(f"{{{_NS['r']}}}id")].lstrip("/")
        out[sheet.get("name", "")] = target if target.startswith("xl/") else f"xl/{target}"
    return out


def _shared_strings(z: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    root = _xml(z.read("xl/sharedStrings.xml"))
    return ["".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")) for si in root]


def _cell_text(cell: ET.Element, shared: list[str]) -> str:
    kind = cell.get("t")
    if kind == "inlineStr":
        return "".join(t.text or "" for t in cell.iter(f"{{{_NS['m']}}}t"))
    value = cell.find("m:v", _NS)
    if value is None or value.text is None:
        return ""
    return shared[int(value.text)] if kind == "s" else value.text


@lru_cache
def template_lists(path: str | None = None) -> dict[str, tuple[str, ...]]:
    """{"Area": (...), "Categoria": (...), "Status": (...), ...} na ordem do template."""
    with zipfile.ZipFile(path or TEMPLATE) as z:
        book = _xml(z.read("xl/workbook.xml"))
        sheets = _sheet_paths(z)
        shared = _shared_strings(z)
        cache: dict[str, dict[str, str]] = {}
        out: dict[str, tuple[str, ...]] = {}
        for name in book.findall("m:definedNames/m:definedName", _NS):
            label = name.get("name", "")
            match = _RANGE.match((name.text or "").strip())
            if not label.startswith("lst_") or match is None:
                continue
            sheet = match["sheet"]
            if sheet not in cache:
                root = _xml(z.read(sheets[sheet]))
                cache[sheet] = {
                    c.get("r", ""): _cell_text(c, shared) for c in root.iter(f"{{{_NS['m']}}}c")
                }
            cells = cache[sheet]
            values = [
                cells.get(f"{match['col']}{row}", "").strip()
                for row in range(int(match["first"]), int(match["last"]) + 1)
            ]
            out[label.removeprefix("lst_")] = tuple(v for v in values if v)
    for required in ("Area", "Categoria", "Status"):
        if not out.get(required):
            raise TemplateListError(f"lista {required} ausente no template")
    return out


def areas() -> tuple[str, ...]:
    return template_lists()["Area"]


def categories() -> tuple[str, ...]:
    return template_lists()["Categoria"]


def statuses() -> tuple[str, ...]:
    return template_lists()["Status"]


def in_list(value: str | None, options: tuple[str, ...]) -> str | None:
    """O valor exato da lista (sem diferença de espaços), ou None."""
    if not value:
        return None
    wanted = " ".join(value.split())
    return next((o for o in options if o == wanted), None)
