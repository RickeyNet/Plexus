"""The stdlib ``.xlsx`` writer: one tab per sheet, fitted columns, a frozen bold header."""

from __future__ import annotations

import io
import math
import xml.etree.ElementTree as ET  # noqa: N817
import zipfile

import pytest
from netcontrol.xlsx import (
    BORDER_COLOR,
    HEADER_BOLD,
    HEADER_FILL,
    HEADER_FILTER,
    MAX_WIDTH,
    MIN_WIDTH,
    PADDING,
    SHEET_FILL,
    TEXT_COLOR,
    Sheet,
    column_name,
    fitted_widths,
    text_width,
    workbook,
    workbook_of,
)

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _parts(payload: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


def test_column_names_run_past_z():
    assert [column_name(i) for i in (0, 1, 25, 26, 27, 51, 52, 701, 702)] == [
        "A",
        "B",
        "Z",
        "AA",
        "AB",
        "AZ",
        "BA",
        "ZZ",
        "AAA",
    ]
    with pytest.raises(ValueError):
        column_name(-1)


def _fit(width: float) -> float:
    """``width`` plus the padding, rounded up to a quarter character."""
    return math.ceil((width + PADDING) * 4) / 4


def test_text_width_counts_narrow_and_wide_characters():
    assert text_width("0123") == 4
    assert text_width("il.,") == 2
    assert text_width("ABC") == pytest.approx(3.6)
    assert text_width("mW") == pytest.approx(2.8)
    assert text_width("") == 0


def test_widths_fit_the_longest_text_within_bounds():
    columns = ["Id", "Name", "Summary"]
    rows = [[1, "VLAN 10 Data", "short"], [22, "VLAN 110 Users", "x" * 200], [None, "a\nmuch longer second line", ""]]
    id_header = _fit(text_width("Id") * HEADER_BOLD + HEADER_FILTER)
    assert fitted_widths(columns, rows) == [
        id_header,  # the header and its filter button, wider than the ids
        _fit(text_width("much longer second line")),
        MAX_WIDTH,  # wider text wraps
    ]
    # Only the header: bold, beside its filter button, never under the minimum.
    heading = "A considerably longer heading"
    assert fitted_widths(["", heading], []) == [MIN_WIDTH, _fit(text_width(heading) * HEADER_BOLD + HEADER_FILTER)]
    # A header longer than its cells sets the width, so its title is never cut.
    assert fitted_widths(["Targets failing"], [[3], [12]])[0] > text_width("Targets failing") + HEADER_FILTER


def test_workbook_is_a_well_formed_package_with_the_rows_as_cells():
    rows = [
        ["Branch A", 10, "10.1.10.0/24", True, 'Rule 1 (deny any, "guest") <denies> & more'],
        ["Branch B", None, "10.1.20.0/24", False, "line one\nline two"],
        ["Bad \x00 control", 3.5, "", None, "tab\tkept"],
    ]
    parts = _parts(workbook(["Site", "VLAN", "CIDR", "In VPN", "Decided by"], rows, sheet="Reach/ability: [x]"))
    assert set(parts) == {
        "[Content_Types].xml",
        "_rels/.rels",
        "xl/workbook.xml",
        "xl/_rels/workbook.xml.rels",
        "xl/styles.xml",
        "xl/worksheets/sheet1.xml",
    }
    for text in parts.values():
        ET.fromstring(text)  # well-formed

    book = ET.fromstring(parts["xl/workbook.xml"])
    [sheet] = book.iter(f"{_NS}sheet")
    assert sheet.get("name") == "Reach ability   x"
    [name] = book.iter(f"{_NS}definedName")
    assert name.get("name") == "_xlnm._FilterDatabase" and name.text == "'Reach ability   x'!$A$1:$E$4"

    page = ET.fromstring(parts["xl/worksheets/sheet1.xml"])
    assert page.find(f"{_NS}dimension").get("ref") == "A1:E4"
    assert page.find(f"{_NS}autoFilter").get("ref") == "A1:E4"
    pane = page.find(f"{_NS}sheetViews/{_NS}sheetView/{_NS}pane")
    assert (pane.get("ySplit"), pane.get("topLeftCell"), pane.get("state")) == ("1", "A2", "frozen")
    cols = list(page.iter(f"{_NS}col"))
    widths = [float(col.get("width")) for col in cols]
    assert widths[0] == _fit(text_width("Bad  control")) and widths[2] == _fit(text_width("10.1.10.0/24"))
    assert all(col.get("customWidth") == "1" for col in cols[:5])
    # Every column, and the rest of the sheet past the table, takes the sheet fill.
    assert all(col.get("style") == "3" for col in cols)
    assert (cols[5].get("min"), cols[5].get("max")) == ("6", "16384")

    table = page.find(f"{_NS}sheetData")
    lines = list(table.iter(f"{_NS}row"))
    assert [line.get("r") for line in lines] == ["1", "2", "3", "4"]

    def cells(line) -> dict[str, tuple[str | None, str | None, str | None]]:
        found = {}
        for cell in line.iter(f"{_NS}c"):
            value = cell.find(f"{_NS}v")
            text = cell.find(f"{_NS}is/{_NS}t")
            found[cell.get("r")] = (
                cell.get("s"),
                value.text if value is not None else None,
                text.text if text is not None else None,
            )
        return found

    header = cells(lines[0])
    assert header["A1"] == ("1", None, "Site") and header["E1"] == ("1", None, "Decided by")
    first = cells(lines[1])
    assert first["A2"] == ("2", None, "Branch A")  # text wraps
    assert first["B2"] == ("2", "10", None)  # a number, not text
    assert first["D2"] == ("2", None, "Yes")
    assert first["E2"] == ("2", None, 'Rule 1 (deny any, "guest") <denies> & more')
    second = cells(lines[2])
    assert second["B3"] == ("2", None, None)  # an empty cell keeps its fill and outline
    assert second["D3"] == ("2", None, "No") and second["E3"] == ("2", None, "line one\nline two")
    third = cells(lines[3])
    assert third["A4"] == ("2", None, "Bad  control") and third["B4"] == ("2", "3.5", None)
    assert third["C4"] == third["D4"] == ("2", None, None) and third["E4"] == ("2", None, "tab\tkept")

    # Style 1 is the bold header on the darker grey, style 2 a wrapping cell
    # of the table and style 3 the sheet, both on the lighter grey; text is black.
    styles = ET.fromstring(parts["xl/styles.xml"])
    xfs = list(styles.find(f"{_NS}cellXfs"))
    assert styles.find(f"{_NS}cellXfs").get("count") == str(len(xfs)) == "4"
    fills = [f.find(f"{_NS}patternFill/{_NS}fgColor") for f in styles.find(f"{_NS}fills")]
    fill = {i: c.get("rgb") for i, c in enumerate(fills) if c is not None}
    assert fill == {2: SHEET_FILL, 3: HEADER_FILL}
    assert {c.get("rgb") for c in styles.iter(f"{_NS}color") if c.get("rgb") != BORDER_COLOR} == {TEXT_COLOR}
    header_xf, cell_xf, sheet_xf = xfs[1], xfs[2], xfs[3]
    assert (header_xf.get("fontId"), header_xf.get("fillId"), header_xf.get("borderId")) == ("1", "3", "1")
    assert header_xf.find(f"{_NS}alignment").get("vertical") == "top"
    wrap = cell_xf.find(f"{_NS}alignment")
    assert (cell_xf.get("fillId"), cell_xf.get("borderId"), wrap.get("wrapText"), wrap.get("vertical")) == (
        "2",
        "1",
        "1",
        "top",
    )
    assert (sheet_xf.get("fillId"), sheet_xf.get("borderId")) == ("2", "0")


def test_workbook_of_several_sheets_gives_each_its_own_tab():
    sheets = [
        Sheet("All", ["Site", "Verdict"], [["A", "Allowed"], ["B", "Blocked"]]),
        Sheet("Allowed", ["Site", "Verdict"], [["A", "Allowed"]]),
        Sheet("Blocked", ["Site", "Verdict"], [["B", "Blocked"]]),
        Sheet("Check incomplete", ["Site", "Verdict"], []),
        Sheet("blocked", ["Note"], [["a repeated title, case aside"]]),
        Sheet("", ["Note"], []),
    ]
    parts = _parts(workbook_of(sheets))
    assert [name for name in parts if name.startswith("xl/worksheets/")] == [
        f"xl/worksheets/sheet{n}.xml" for n in range(1, 7)
    ]
    for text in parts.values():
        ET.fromstring(text)
    assert parts["[Content_Types].xml"].count("/xl/worksheets/sheet") == 6

    book = ET.fromstring(parts["xl/workbook.xml"])
    tabs = [
        (
            s.get("name"),
            s.get("sheetId"),
            s.get(f"{{{'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}}}id"),
        )
        for s in book.iter(f"{_NS}sheet")
    ]
    assert tabs == [
        ("All", "1", "rId1"),
        ("Allowed", "2", "rId2"),
        ("Blocked", "3", "rId3"),
        ("Check incomplete", "4", "rId4"),
        ("blocked (2)", "5", "rId5"),
        ("Sheet6", "6", "rId6"),
    ]
    names = [(n.get("localSheetId"), n.text) for n in book.iter(f"{_NS}definedName")]
    assert names[0] == ("0", "'All'!$A$1:$B$3") and names[3] == ("3", "'Check incomplete'!$A$1:$B$1")
    rels = ET.fromstring(parts["xl/_rels/workbook.xml.rels"])
    targets = {r.get("Id"): r.get("Target") for r in rels}
    assert targets["rId3"] == "worksheets/sheet3.xml" and targets["rId7"] == "styles.xml"

    blocked = ET.fromstring(parts["xl/worksheets/sheet3.xml"])
    assert [line.get("r") for line in blocked.iter(f"{_NS}row")] == ["1", "2"]
    assert "B" in {t.text for t in blocked.iter(f"{_NS}t")} and "A" not in {t.text for t in blocked.iter(f"{_NS}t")}
    empty = ET.fromstring(parts["xl/worksheets/sheet4.xml"])
    assert [line.get("r") for line in empty.iter(f"{_NS}row")] == ["1"]
    with pytest.raises(ValueError):
        workbook_of([])


def test_workbook_with_no_rows_still_has_its_header():
    parts = _parts(workbook(["Only"], []))
    page = ET.fromstring(parts["xl/worksheets/sheet1.xml"])
    assert page.find(f"{_NS}dimension").get("ref") == "A1:A1"
    assert [line.get("r") for line in page.iter(f"{_NS}row")] == ["1"]
    assert "sheet1" in ET.fromstring(parts["xl/workbook.xml"]).find(f"{_NS}sheets/{_NS}sheet").get("name").lower()
