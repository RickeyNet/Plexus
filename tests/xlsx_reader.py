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
