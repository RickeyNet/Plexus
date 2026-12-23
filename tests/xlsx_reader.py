"""Read a workbook written by ``netcontrol.xlsx`` back, for the export tests."""

from __future__ import annotations

import io
import re
import zipfile
from xml.etree import ElementTree

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def sheets(payload: bytes) -> dict[str, list[list[str]]]:
    """Each tab of an exported workbook by title, as rows of cell texts."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        titles = [s.get("name") or "" for s in workbook.iter(f"{_NS}sheet")]
        out: dict[str, list[list[str]]] = {}
        for number, title in enumerate(titles, start=1):
            sheet = ElementTree.fromstring(archive.read(f"xl/worksheets/sheet{number}.xml"))
            rows = []
            for row in sheet.iter(f"{_NS}row"):
                cells: dict[int, str] = {}
                for cell in row:
                    column = re.match(r"[A-Z]+", cell.get("r") or "A")
                    index = 0
                    for letter in column.group(0) if column else "A":
                        index = index * 26 + ord(letter) - 64
                    cells[index - 1] = "".join(t.text or "" for t in cell.iter() if t.tag.endswith(("}t", "}v")))
                rows.append([cells.get(i, "") for i in range(max(cells, default=-1) + 1)])
            out[title] = rows
    return out


def band_rules(payload: bytes) -> dict[str, list[dict[str, str]]]:
    """The shaded-rows rules of each tab by title, in file order: the
    ``range`` each covers, its ``formula``, its ``priority`` and the ``fill``
    (ARGB) of the rows it shades, read from the differential format it names
    in the style sheet. Empty for a tab with no conditional formatting."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        titles = [s.get("name") or "" for s in workbook.iter(f"{_NS}sheet")]
        styles = ElementTree.fromstring(archive.read("xl/styles.xml"))
        formats = list(styles.iter(f"{_NS}dxf"))
        out: dict[str, list[dict[str, str]]] = {}
        for number, title in enumerate(titles, start=1):
            sheet = ElementTree.fromstring(archive.read(f"xl/worksheets/sheet{number}.xml"))
            out[title] = []
            for block in sheet.findall(f"{_NS}conditionalFormatting"):
                (rule,) = block.findall(f"{_NS}cfRule")
                fill = formats[int(rule.get("dxfId") or 0)].find(f"{_NS}fill/{_NS}patternFill/{_NS}bgColor")
                out[title].append(
                    {
                        "range": block.get("sqref") or "",
                        "formula": rule.findtext(f"{_NS}formula") or "",
                        "priority": rule.get("priority") or "",
                        "fill": (fill.get("rgb") or "") if fill is not None else "",
                    }
                )
    return out


def banding(payload: bytes) -> dict[str, dict[str, str] | None]:
    """The one shaded-rows rule of each tab by title: its ``range``,
    ``formula`` and ``fill`` (see ``band_rules``). ``None`` for a tab with
    no conditional formatting; a tab with several rules is an error."""
    out: dict[str, dict[str, str] | None] = {}
    for title, rules in band_rules(payload).items():
        if not rules:
            out[title] = None
            continue
        (rule,) = rules
        out[title] = {key: rule[key] for key in ("range", "formula", "fill")}
    return out
