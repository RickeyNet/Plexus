"""The IPAM subnet export: the rows of the workbook, and the route.

Every name and address below is invented test data.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import io
import ipaddress
import os
import zipfile

import netcontrol.routes.ipam as ipam_routes
import pytest
import routes.database as db_module
from netcontrol import xlsx
from netcontrol.ipam_export import (
    MAX_NAMES,
    SUBNET_COLUMNS,
    source_rows,
    subnet_columns,
    subnet_rows,
    subnets_workbook,
    summary_rows,
)
from netcontrol.routes import state
from netcontrol.xlsx import XLSX_MEDIA_TYPE, capped

import xlsx_reader
from mcp_helpers import CsrfClient, admin_client, user_client


def _column(rows: list[list], name: str) -> list:
    return [row[SUBNET_COLUMNS.index(name)] for row in rows]


def test_capped_lists_say_how_many_more():
    assert capped(["a", "b"], 2) == ["a", "b"]
    assert capped(["a", "b", "c", "d"], 2) == ["a", "b", "... and 2 more"]
    assert capped([], 3) == []


def test_rows_are_by_address_and_carry_the_prefix_records():
    subnets = [
        {
            "subnet": "2001:db8::/64",
            "version": 6,
            "prefix_length": 64,
            "total_addresses": 2**64,
            "total_count": 2**64 - 2,
        },
        {"subnet": "198.51.100.0/24", "version": 4, "prefix_length": 24, "vrf_name": "blue"},
        {"subnet": "192.0.2.128/25", "version": 4, "prefix_length": 25},
        {"subnet": "192.0.2.0/24", "version": 4, "prefix_length": 24, "total_addresses": 256, "total_count": 254},
        {"subnet": "not-a-subnet", "version": 0, "prefix_length": 0},
        {
            "subnet": "198.51.100.0/24",
            "version": 4,
            "prefix_length": 24,
            "vrf_name": "",
            "vlan_ids": ["10", "20"],
            "source_types": ["inventory", "local"],
            "used_by": ["On-prem", "AWS", "Meraki", "Plexus"],
            "group_names": ["Core", "Access"],
            "inventory_host_count": 3,
            "gateways_preview": ["core-sw-01 (Vlan10)", "core-sw-02 (Vlan10)"],
            "allocated_address_count": 2,
            "reserved_address_count": 9,
            "available_address_count": 243,
            "utilization_pct": 0.8,
            "cloud_resource_names_preview": ["prod-vpc"],
            "topology_sites_preview": ["Branch-A (VLAN 10)", "Branch-B (VLAN 10)", "Branch-A (VLAN 10)"],
            "topology_providers": ["cato", "meraki"],
            "external_allocation_count": 4,
            "overlap_count": 1,
            "reach_counts": {"routed": 2, "local": 38, "nat": 0, "unknown": 0},
            "tags": [{"id": 1, "name": "prod"}, {"id": 2, "name": "pci"}],
            "custom_fields": {"owner": "Network team", "zones": ["dmz", "lab"]},
        },
    ]
    records = [
        {"subnet": "198.51.100.0/24", "vrf": "", "description": "Lab servers", "source_name": "Plexus (Built-in)"},
        {"subnet": "198.51.100.0/24", "vrf": "", "description": "Lab", "source_name": "IPAM Lab", "status": "active"},
        {"subnet": "198.51.100.0/24", "vrf": "", "description": "Lab", "source_name": "IPAM Lab", "site": "HQ"},
        {"subnet": "198.51.100.0/24", "vrf": "blue", "description": "Blue tenant", "source_name": "IPAM Lab"},
        {"subnet": "203.0.113.0/24", "vrf": "", "description": "Not in the overview"},
    ]
    fields = [
        {"key": "owner", "label": "Owner"},
        {"key": "zones", "label": "Zones"},
        {"key": "unset", "label": "Unset"},
    ]

    rows = subnet_rows(subnets, records, fields)
    assert subnet_columns(fields) == [*SUBNET_COLUMNS, "Owner", "Zones", "Unset"]
    assert all(len(row) == len(SUBNET_COLUMNS) + 3 for row in rows)
    # IPv4 before IPv6, by address, the wider range first, a VRF after no VRF.
    assert [(row[0], row[1]) for row in rows] == [
        ("192.0.2.0/24", ""),
        ("192.0.2.128/25", ""),
        ("198.51.100.0/24", ""),
        ("198.51.100.0/24", "blue"),
        ("2001:db8::/64", ""),
        ("not-a-subnet", ""),
    ]
    row = dict(zip(subnet_columns(fields), rows[2], strict=True))
    assert row["VLANs"] == "10, 20"
    assert row["Used by"] == "On-prem, AWS, Meraki, Plexus"
    assert row["Description"] == "Lab servers, Lab"
    assert row["IPAM sources"] == "Plexus (Built-in), IPAM Lab"
    assert (row["IPAM status"], row["Site"]) == ("active", "HQ")
    assert (row["IP version"], row["Prefix length"]) == (4, 24)
    assert (row["Allocated"], row["Reserved"], row["Available"], row["Utilization %"]) == (2, 9, 243, 0.8)
    assert row["Sources"] == "inventory, local"
    assert row["Inventory groups"] == "Core, Access" and row["Inventory hosts"] == 3
    assert row["Gateways"] == "core-sw-01 (Vlan10), core-sw-02 (Vlan10)"
    assert row["Cloud resources"] == "prod-vpc"
    assert row["Topology sites"] == "Branch-A (VLAN 10), Branch-B (VLAN 10)"
    assert row["Topology providers"] == "cato, meraki"
    assert (row["External allocations"], row["Overlaps"]) == (4, 1)
    assert row["Reach"] == "local at 38, routed at 2"
    # A subnet no site or VPC holds has no reach.
    assert _column(rows, "Reach")[0] == ""
    assert row["Tags"] == "prod, pci"
    assert (row["Owner"], row["Zones"], row["Unset"]) == ("Network team", "dmz, lab", None)
    # The same range in a VRF takes only that VRF's record.
    assert _column(rows, "Description")[3] == "Blue tenant"
    # A count a spreadsheet cannot hold exactly is written as text.
    assert _column(rows, "Total addresses")[0] == 256
    assert _column(rows, "Total addresses")[4] == str(2**64)
    assert _column(rows, "Usable addresses")[4] == str(2**64 - 2)
    # A subnet that does not parse still has a row, with no version.
    assert (_column(rows, "IP version")[5], _column(rows, "Prefix length")[5]) == (None, None)


def test_rows_and_summary_carry_the_seen_addresses():
    rows = subnet_rows(
        [
            {
                "subnet": "192.0.2.0/24",
                "version": 4,
                "allocated_address_count": 2,
                "seen_address_count": 5,
                "unrecorded_address_count": 3,
                "in_use_address_count": 6,
                "reserved_address_count": 10,
                "available_address_count": 238,
                "utilization_pct": 2.4,
            }
        ]
    )
    row = dict(zip(SUBNET_COLUMNS, rows[0], strict=True))
    assert (row["Allocated"], row["Seen"], row["Unrecorded"], row["In use"]) == (2, 5, 3, 6)
    assert (row["Available"], row["Utilization %"]) == (238, 2.4)
    summary = dict(
        summary_rows(
            {"seen_window_days": 7, "seen_address_count": 9, "unrecorded_address_count": 4},
            generated_at="x",
            exported=1,
        )
    )
    assert (summary["Addresses seen (last 7 days)"], summary["Seen, not recorded"]) == (9, 4)


def test_a_cell_lists_at_most_max_names():
    sites = [f"Site {n}" for n in range(MAX_NAMES + 7)]
    rows = subnet_rows([{"subnet": "192.0.2.0/24", "version": 4, "topology_sites_preview": sites}])
    listed = _column(rows, "Topology sites")[0].split(", ")
    assert listed[:MAX_NAMES] == sites[:MAX_NAMES] and listed[MAX_NAMES:] == ["... and 7 more"]


def test_summary_names_the_selection_and_the_counts():
    summary = dict(
        summary_rows(
            {
                "inventory_host_count": 12,
                "unplaced_host_count": 4,
                "inventory_subnets": 6,
                "overlap_count": 2,
                "vpn_overlap_count": 1,
                "shadowed_overlap_count": 1,
                "shared_local_count": 7,
                "cloud_range_count": 5,
                "vrf_count": 3,
            },
            generated_at="2026-01-01 00:00:00",
            exported=40,
            group="Core / Edge",
            include_cloud=False,
        )
    )
    assert summary["Generated (UTC)"] == "2026-01-01 00:00:00"
    assert summary["Inventory group"] == "Core / Edge"
    assert (summary["Cloud CIDRs"], summary["Topology subnets"]) == ("Left out", "Included")
    assert summary["Inferred subnets"] == "Left out"
    assert (summary["Hosts in no known subnet"], summary["On-prem subnets"]) == (4, 6)
    assert (summary["Subnets in this export"], summary["Tracked hosts"], summary["VRFs"]) == (40, 12, 3)
    assert (summary["Overlapping ranges"], summary["Overlapping ranges both in a VPN"]) == (2, 1)
    assert summary["Ranges advertised at one site, local at another"] == 1
    assert summary["Shared local ranges (not findings)"] == 7
    assert summary["Ranges inside cloud networks (not findings)"] == 5
    assert summary["External subnets"] == 0
    assert dict(summary_rows({}, generated_at="x", exported=0))["Inventory group"] == "All groups"


# ── The route ────────────────────────────────────────────────────────────────


def _parts(payload: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


def _overview(count: int) -> dict:
    return {"subnets": [{"subnet": f"192.0.2.{n * 8}/29", "version": 4, "prefix_length": 29} for n in range(count)]}


def test_workbook_shades_every_other_row_of_both_tabs():
    payload = subnets_workbook(_overview(5), generated_at="2026-01-01 00:00")
    rule = "MOD(SUBTOTAL(103,$A$2:$A2),2)=0"
    last = xlsx.column_name(len(SUBNET_COLUMNS) - 1)
    summary_rows_count = len(xlsx_reader.sheets(payload)["Summary"])
    # The rule covers the data rows only (never the header), counts the rows
    # in view in a column with no empty cell, and fills with the light shade.
    assert xlsx_reader.banding(payload) == {
        "Subnets": {"range": f"A2:{last}6", "formula": rule, "fill": xlsx.BAND_FILL},
        "Summary": {"range": f"A2:B{summary_rows_count}", "formula": rule, "fill": xlsx.BAND_FILL},
    }
    assert xlsx.BAND_FILL not in (xlsx.SHEET_FILL, xlsx.HEADER_FILL)
    parts = _parts(payload)
    for name in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"):
        sheet = parts[name]
        # The header stays frozen and filtered, the widths fitted, and no cell
        # carries the shade itself: every data cell keeps the one cell style.
        assert '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>' in sheet
        assert "<autoFilter ref=" in sheet and 'customWidth="1"' in sheet
        assert sheet.index("</sheetData>") < sheet.index("<autoFilter") < sheet.index("<conditionalFormatting")
        assert {s for s in sheet.split("<row ")[2].split('s="')[1:] if not s.startswith("2")} == set()
    assert parts["xl/styles.xml"].index("</cellStyles>") < parts["xl/styles.xml"].index("<dxfs ")


def test_banding_counts_a_column_with_no_empty_cell():
    # Column A has an empty cell, so the count goes by column B; with no full
    # column the rule goes by the row number.
    by_b = xlsx.workbook_of([xlsx.Sheet("T", ("A", "B"), [["x", 0], [None, 1], ["", 2]], banded=True)])
    assert xlsx_reader.banding(by_b)["T"] == {
        "range": "A2:B4",
        "formula": "MOD(SUBTOTAL(103,$B$2:$B2),2)=0",
        "fill": xlsx.BAND_FILL,
    }
    by_row = xlsx.workbook_of([xlsx.Sheet("T", ("A", "B"), [["x", None], [None, 1], ["y"]], banded=True)])
    assert xlsx_reader.banding(by_row)["T"]["formula"] == "MOD(ROW(),2)=1"


def test_banding_of_a_long_sheet_counts_in_spans(monkeypatch):
    # One rule over a whole sheet counts from the first data row down to
    # every row it shades, which slows a spreadsheet the further down it is
    # scrolled. Past the span each rule counts from its own first row.
    assert xlsx.BAND_SPAN % 2 == 0 and xlsx.BAND_SPAN >= 1000
    monkeypatch.setattr(xlsx, "BAND_SPAN", 4)
    rows = [[f"192.0.2.{n}", None] for n in range(9)]
    long = xlsx.workbook_of([xlsx.Sheet("T", ("A", "B"), rows, banded=True)])
    assert xlsx_reader.band_rules(long)["T"] == [
        {"range": "A2:B5", "formula": "MOD(SUBTOTAL(103,$A$2:$A2),2)=0", "priority": "1", "fill": xlsx.BAND_FILL},
        {"range": "A6:B9", "formula": "MOD(SUBTOTAL(103,$A$6:$A6),2)=0", "priority": "2", "fill": xlsx.BAND_FILL},
        {"range": "A10:B10", "formula": "MOD(SUBTOTAL(103,$A$10:$A10),2)=0", "priority": "3", "fill": xlsx.BAND_FILL},
    ]
    sheet = _parts(long)["xl/worksheets/sheet1.xml"]
    assert sheet.index("<autoFilter") < sheet.index("<conditionalFormatting") and sheet.endswith("</worksheet>")
    # Exactly one span of rows is still one rule, and the row-number rule,
    # which costs the same on every row, stays one rule however long.
    exact = xlsx.workbook_of([xlsx.Sheet("T", ("A",), [["x"]] * 4, banded=True)])
    assert [rule["range"] for rule in xlsx_reader.band_rules(exact)["T"]] == ["A2:A5"]
    by_row = xlsx.workbook_of([xlsx.Sheet("T", ("A",), [[None]] * 9, banded=True)])
    assert xlsx_reader.banding(by_row)["T"] == {"range": "A2:A10", "formula": "MOD(ROW(),2)=1", "fill": xlsx.BAND_FILL}


def test_spreadsheet_library_reads_every_span_rule(monkeypatch):
    # A spreadsheet library reads every rule back, each over its own rows.
    monkeypatch.setattr(xlsx, "BAND_SPAN", 4)
    rows = [[f"192.0.2.{n}", None] for n in range(9)]
    long = xlsx.workbook_of([xlsx.Sheet("T", ("A", "B"), rows, banded=True)])
    openpyxl = _spreadsheet_library()
    read = openpyxl.load_workbook(io.BytesIO(long))["T"].conditional_formatting
    assert sorted(str(block.sqref) for block in read) == ["A10:B10", "A2:B5", "A6:B9"]


def test_banded_workbook_with_no_data_rows_is_valid():
    payload = subnets_workbook({"subnets": []}, generated_at="2026-01-01 00:00")
    rules = xlsx_reader.banding(payload)
    # No data row: no range to format, so the Subnets tab has no rule.
    assert rules["Subnets"] is None and rules["Summary"] is not None
    assert xlsx_reader.sheets(payload)["Subnets"] == [subnet_columns()]
    sheet = _parts(payload)["xl/worksheets/sheet1.xml"]
    assert "<autoFilter ref=" in sheet and 'state="frozen"' in sheet
    nothing = xlsx.workbook_of([xlsx.Sheet("None", ("Only",), [], banded=True)])
    assert xlsx_reader.banding(nothing) == {"None": None}
    assert xlsx_reader.sheets(nothing) == {"None": [["Only"]]}


def test_unbanded_workbook_is_unchanged():
    payload = xlsx.workbook_of(
        [
            xlsx.Sheet("Plain", ("Name", "Count"), [["alpha", 1], ["beta\nline", None], [True, 2.5]]),
            xlsx.Sheet("Empty", ("Only",), []),
        ]
    )
    assert xlsx_reader.banding(payload) == {"Plain": None, "Empty": None}
    parts = _parts(payload)
    assert all("dxf" not in part and "conditionalFormatting" not in part for part in parts.values())
    # The parts of this workbook as the writer made them before it could shade
    # rows: the workbooks that do not ask for shading come out the same.
    digest = hashlib.sha256()
    for name, part in parts.items():
        digest.update(name.encode())
        digest.update(part.encode("utf-8"))
    assert digest.hexdigest() == "ca5c619523c046f5abd6310d943650945aa7d1f10780d39e2117e372163a05b6"


def _spreadsheet_library():
    """openpyxl, from requirements-dev.txt.

    A dev venv made before it was listed skips these tests; CI installs
    requirements-dev.txt, so there a missing library fails instead of skipping.
    """
    if os.environ.get("CI"):
        return importlib.import_module("openpyxl")
    return pytest.importorskip("openpyxl")


@pytest.mark.parametrize("count", [0, 1, 7])
def test_banded_workbook_opens_in_a_spreadsheet_library(count):
    openpyxl = _spreadsheet_library()
    payload = subnets_workbook(_overview(count), generated_at="2026-01-01 00:00")
    book = openpyxl.load_workbook(io.BytesIO(payload))
    assert book.sheetnames == ["Subnets", "Summary"]
    subnets = book["Subnets"]
    assert subnets.max_row == count + 1 and subnets.freeze_panes == "A2" and subnets.auto_filter.ref
    ranges = [str(block.sqref) for block in subnets.conditional_formatting]
    assert ranges == ([f"A2:{xlsx.column_name(len(SUBNET_COLUMNS) - 1)}{count + 1}"] if count else [])


# ── One sheet per source ─────────────────────────────────────────────────────

_LONG_EAST = "External address management system east"
_LONG_WEST = "External address management system west"


def _held(subnet: str, *holders: str) -> dict:
    return {"subnet": subnet, "version": 4, "prefix_length": 24, "used_by": list(holders)}


def _shared_overview() -> dict:
    """Subnets out of address order: one two sources hold, one nobody holds,
    and holders whose names collide as sheet names."""
    return {
        "subnets": [
            _held("203.0.113.0/24", "Meraki"),
            _held("198.51.100.0/24"),
            _held("192.0.2.0/24", "On-prem", "Meraki"),
            _held("192.0.2.128/25", _LONG_WEST, "NETBOX", "Summary"),
            _held("192.0.2.0/25", _LONG_EAST, "NetBox", "a/b"),
        ]
    }


def test_a_source_named_history_gets_a_sheet_name_a_spreadsheet_accepts():
    """``History`` is a sheet name Excel keeps for itself, whatever the case."""
    names = ["History", "history", " 'HISTORY' ", "His/tory", "History log", "History_", ""]
    payload = xlsx.workbook_of([xlsx.Sheet(name, ("A",), [["x"]]) for name in names])
    titles = list(xlsx_reader.sheets(payload))
    assert titles == ["History_", "history_ (2)", "HISTORY_ (3)", "His tory", "History log", "History_ (4)", "Sheet7"]
    assert all(title.lower() != "history" for title in titles)
    # In the IPAM workbook, a holder of that name keeps its rows under the new name.
    overview = {"subnets": [_held("192.0.2.0/24", "History")]}
    book = xlsx_reader.sheets(subnets_workbook(overview, generated_at="2026-01-01 00:00"))
    assert list(book) == ["Subnets", "Summary", "History_"]
    assert [row[0] for row in book["History_"][1:]] == ["192.0.2.0/24"]


def test_source_rows_put_a_shared_subnet_under_each_holder():
    subnets = _shared_overview()["subnets"]
    by_source = source_rows(subnets)
    every = subnet_rows(subnets)
    # The holders by name whatever the case; each with its rows by address.
    assert list(by_source) == ["a/b", _LONG_EAST, _LONG_WEST, "Meraki", "NETBOX", "NetBox", "On-prem", "Summary"]
    assert [row[0] for row in by_source["Meraki"]] == ["192.0.2.0/24", "203.0.113.0/24"]
    assert [row[0] for row in by_source["On-prem"]] == ["192.0.2.0/24"]
    # The rows are those of Subnets, cell for cell.
    assert by_source["Meraki"] == [row for row in every if row[0] in ("192.0.2.0/24", "203.0.113.0/24")]
    # A subnet nobody holds is under no holder; a blank or repeated name counts once or not at all.
    assert all(row[0] != "198.51.100.0/24" for rows in by_source.values() for row in rows)
    repeated = source_rows([_held("192.0.2.0/24", "Meraki", " ", "", "Meraki")])
    assert list(repeated) == ["Meraki"] and len(repeated["Meraki"]) == 1
    assert source_rows([]) == {} and source_rows([_held("192.0.2.0/24")]) == {}


def test_workbook_has_one_sheet_per_source_after_subnets_and_summary():
    fields = [{"key": "owner", "label": "Owner"}]
    payload = subnets_workbook(_shared_overview(), custom_fields=fields, generated_at="2026-01-01 00:00")
    book = xlsx_reader.sheets(payload)
    titles = list(book)
    # Names over 31 characters are cut and made distinct, names alike but for
    # the case too, a forbidden character is replaced, and a holder named as
    # a fixed sheet does not take its place.
    assert titles == [
        "Subnets",
        "Summary",
        "a b",
        "External address management sys",
        "External address management (2)",
        "Meraki",
        "NETBOX",
        "NetBox (2)",
        "On-prem",
        "Summary (2)",
    ]
    assert all(0 < len(title) <= 31 for title in titles)
    assert len({title.lower() for title in titles}) == len(titles)
    subnets = book["Subnets"]
    assert [row[0] for row in subnets[1:]] == [
        "192.0.2.0/24",
        "192.0.2.0/25",
        "192.0.2.128/25",
        "198.51.100.0/24",
        "203.0.113.0/24",
    ]
    by_cidr = {row[0]: row for row in subnets[1:]}
    # The columns of Subnets (custom fields included), the rows by address.
    assert book["Meraki"] == [subnets[0], by_cidr["192.0.2.0/24"], by_cidr["203.0.113.0/24"]]
    assert book["Meraki"][0] == subnet_columns(fields)
    assert book["On-prem"] == [subnets[0], by_cidr["192.0.2.0/24"]]
    assert book["External address management sys"] == [subnets[0], by_cidr["192.0.2.0/25"]]
    assert book["External address management (2)"] == [subnets[0], by_cidr["192.0.2.128/25"]]
    assert book["NetBox (2)"] == [subnets[0], by_cidr["192.0.2.0/25"]]
    assert book["Summary (2)"] == [subnets[0], by_cidr["192.0.2.128/25"]]
    # The subnet nobody holds is on Subnets only.
    assert [title for title, rows in book.items() if any(r[0] == "198.51.100.0/24" for r in rows)] == ["Subnets"]
    # Summary: one line per source, by its full name, with its subnet count.
    summary = {row[0]: row[1] for row in book["Summary"][1:]}
    assert summary["Subnets in this export"] == "5"
    assert {k: v for k, v in summary.items() if k.startswith("Subnets held by ")} == {
        "Subnets held by a/b": "1",
        f"Subnets held by {_LONG_EAST}": "1",
        f"Subnets held by {_LONG_WEST}": "1",
        "Subnets held by Meraki": "2",
        "Subnets held by NETBOX": "1",
        "Subnets held by NetBox": "1",
        "Subnets held by On-prem": "1",
        "Subnets held by Summary": "1",
    }
    # Every source sheet is banded over its own data rows.
    rules = xlsx_reader.banding(payload)
    last = xlsx.column_name(len(subnet_columns(fields)) - 1)
    assert rules["Meraki"] == {
        "range": f"A2:{last}3",
        "formula": "MOD(SUBTOTAL(103,$A$2:$A2),2)=0",
        "fill": xlsx.BAND_FILL,
    }
    assert all(rules[title] is not None for title in titles)


def test_workbook_with_source_sheets_opens_in_a_spreadsheet_library():
    openpyxl = _spreadsheet_library()
    payload = subnets_workbook(_shared_overview(), generated_at="2026-01-01 00:00")
    book = openpyxl.load_workbook(io.BytesIO(payload))
    assert book.sheetnames == list(xlsx_reader.sheets(payload))
    meraki = book["Meraki"]
    assert meraki.max_row == 3 and meraki.freeze_panes == "A2" and meraki.auto_filter.ref
    assert len(meraki.conditional_formatting) == 1


@pytest.fixture(autouse=True)
def _fresh_limits(monkeypatch):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _group(admin: CsrfClient, name: str) -> int:
    resp = admin.post("/api/inventory", json={"name": name})
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _host(admin: CsrfClient, group_id: int, name: str, ip: str) -> int:
    resp = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": name, "ip_address": ip})
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _gateway(host_id: int, interface: str, address: str, vid: int) -> None:
    """Give a host the interface address its stored configuration would."""
    iface = ipaddress.ip_interface(address)
    row = {
        "interface": interface,
        "interface_key": interface.lower(),
        "address": str(iface.ip),
        "prefix_length": iface.network.prefixlen,
        "network": str(iface.network),
        "vrf_name": "",
        "role": "primary",
        "protocol": "ipv4",
        "svi_vid": vid,
    }
    assert asyncio.run(db_module.replace_host_bindings(host_id, [row], {}))


@pytest.fixture
def address_space(admin, monkeypatch) -> dict[str, int]:
    """Two inventory groups with a device each that is the gateway of its
    subnet, a host no subnet holds, a defined subnet, and one range five
    sites hold (more than the overview previews)."""
    groups = {"core": _group(admin, "export-core"), "edge": _group(admin, "export-edge")}
    _gateway(_host(admin, groups["core"], "core-sw-01", "192.0.2.10"), "Vlan10", "192.0.2.10/24", 10)
    _gateway(_host(admin, groups["edge"], "edge-rtr-01", "198.51.100.20"), "Vlan20", "198.51.100.20/24", 20)
    _host(admin, groups["core"], "lost-01", "100.64.9.9")
    defined = admin.post("/api/ipam/prefixes", json={"subnet": "203.0.113.0/24", "description": "Lab servers"})
    assert defined.status_code == 201, defined.text

    async def _topology() -> list[dict]:
        return [
            {
                "cidr": "192.168.10.0/24",
                "kind": "vlan",
                "name": "VLAN 10 Users",
                "site_name": f"Branch-{n}",
                "site_id": f"site-{n}",
                "provider": "meraki",
                "org_ref": 1,
                "org_name": "Example Org",
                "in_vpn": False,
            }
            for n in range(1, 6)
        ]

    monkeypatch.setattr(ipam_routes, "topology_subnets", _topology)
    return groups


def _export(client: CsrfClient, query: str = "") -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """The export's Subnets rows by CIDR (column -> text) and its Summary."""
    resp = client.get(f"/api/ipam/export{query}")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == XLSX_MEDIA_TYPE
    disposition = resp.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="ipam-subnets-') and disposition.endswith('.xlsx"')
    book = xlsx_reader.sheets(resp.content)
    assert list(book)[:2] == ["Subnets", "Summary"]
    assert xlsx_reader.banding(resp.content)["Summary"] is not None
    header, *rows = book["Subnets"]
    assert header[: len(SUBNET_COLUMNS)] == list(SUBNET_COLUMNS)
    by_subnet = {row[0]: dict(zip(header, [*row, *[""] * (len(header) - len(row))], strict=True)) for row in rows}
    return by_subnet, {row[0]: row[1] for row in book["Summary"][1:]}


def _source_sheets(client: CsrfClient, query: str = "") -> tuple[dict[str, list[str]], dict[str, str]]:
    """The CIDRs of each source sheet of the export, and its Summary."""
    resp = client.get(f"/api/ipam/export{query}")
    assert resp.status_code == 200, resp.text
    book = xlsx_reader.sheets(resp.content)
    subnets = book["Subnets"]
    for title, rows in book.items():
        if title not in ("Subnets", "Summary"):
            # The header and the rows of Subnets, in its order.
            assert rows[0] == subnets[0]
            assert rows[1:] == [row for row in subnets[1:] if row in rows[1:]]
    sheets = {
        title: [row[0] for row in rows[1:]] for title, rows in book.items() if title not in ("Subnets", "Summary")
    }
    return sheets, {row[0]: row[1] for row in book["Summary"][1:]}


@pytest.fixture
def shared_space(admin, address_space, monkeypatch) -> dict[str, int]:
    """``address_space`` with the core subnet also a Meraki VLAN: a subnet
    two sources hold."""
    before = ipam_routes.topology_subnets

    async def _topology() -> list[dict]:
        shared = {
            "cidr": "192.0.2.0/24",
            "kind": "vlan",
            "name": "VLAN 10 Core",
            "site_name": "Branch-1",
            "site_id": "site-1",
            "provider": "meraki",
            "org_ref": 1,
            "org_name": "Example Org",
            "in_vpn": False,
        }
        return [*await before(), shared]

    monkeypatch.setattr(ipam_routes, "topology_subnets", _topology)
    return address_space


def _cloud_subnet(cidr: str) -> None:
    """A subnet a cloud account's discovery found."""

    async def _seed() -> None:
        db = await db_module.get_db()
        try:
            await db.execute(
                "INSERT INTO cloud_accounts (id, provider, name, account_identifier, enabled)"
                " VALUES (1, 'aws', 'Lab AWS', '000000000000', 1)"
            )
            await db.execute(
                "INSERT INTO cloud_resources"
                " (account_id, provider, resource_uid, resource_type, name, region, cidr, metadata_json)"
                " VALUES (1, 'aws', 'subnet-1', 'subnet', 'app-subnet', 'region-1', ?, '{}')",
                (cidr,),
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_seed())


def test_export_has_a_sheet_per_source(admin, shared_space):
    sheets, summary = _source_sheets(admin)
    # By name; the shared subnet is on the sheet of each of its holders.
    assert list(sheets) == ["Meraki", "On-prem", "Plexus"]
    assert sheets["Meraki"] == ["192.0.2.0/24", "192.168.10.0/24"]
    assert sheets["On-prem"] == ["192.0.2.0/24", "198.51.100.0/24"]
    assert sheets["Plexus"] == ["203.0.113.0/24"]
    assert (summary["Subnets held by Meraki"], summary["Subnets held by On-prem"]) == ("2", "2")
    assert summary["Subnets held by Plexus"] == "1" and summary["Subnets in this export"] == "4"


def test_source_sheets_follow_the_choices_of_the_export(admin, shared_space):
    # A source picked: its subnets, and on another's sheet only those it shares.
    sheets, summary = _source_sheets(admin, "?used_by=Meraki")
    assert sheets == {"Meraki": ["192.0.2.0/24", "192.168.10.0/24"], "On-prem": ["192.0.2.0/24"]}
    assert (summary["Subnets held by Meraki"], summary["Subnets held by On-prem"]) == ("2", "1")
    assert "Subnets held by Plexus" not in summary
    # Only there: no other source has a sheet.
    only, _ = _source_sheets(admin, "?used_by=Meraki&used_by_only=true")
    assert only == {"Meraki": ["192.168.10.0/24"]}
    # A source with none of the exported subnets has no sheet.
    no_topology, no_topology_summary = _source_sheets(admin, "?include_topology=false")
    assert list(no_topology) == ["On-prem", "Plexus"] and "Subnets held by Meraki" not in no_topology_summary
    assert no_topology["On-prem"] == ["192.0.2.0/24", "198.51.100.0/24"]
    # The guessed subnets on request, on a sheet of their own.
    inferred, _ = _source_sheets(admin, "?include_inferred=true")
    assert "100.64.9.0/24" in inferred["On-prem (inferred)"]
    assert "On-prem (inferred)" not in _source_sheets(admin)[0]
    # An inventory group: the sheets of its subnets' holders.
    edge, _ = _source_sheets(admin, f"?group_id={shared_space['edge']}")
    assert edge == {"On-prem": ["198.51.100.0/24"]}
    # A cloud subnet, one of them shared with a device: on the cloud's sheet
    # unless the export leaves the cloud subnets out.
    _cloud_subnet("198.51.100.0/24")
    cloud, cloud_summary = _source_sheets(admin)
    assert list(cloud) == ["AWS", "Meraki", "On-prem", "Plexus"]
    assert cloud["AWS"] == ["198.51.100.0/24"] and cloud_summary["Subnets held by AWS"] == "1"
    assert cloud["On-prem"] == ["192.0.2.0/24", "198.51.100.0/24"]
    no_cloud, no_cloud_summary = _source_sheets(admin, "?include_cloud=false")
    assert list(no_cloud) == ["Meraki", "On-prem", "Plexus"] and "Subnets held by AWS" not in no_cloud_summary
    assert no_cloud["On-prem"] == ["192.0.2.0/24", "198.51.100.0/24"]
    assert no_cloud_summary["Cloud CIDRs"] == "Left out" and cloud_summary["Cloud CIDRs"] == "Included"


def test_source_sheets_of_a_scoped_account_hold_its_subnets_only(admin, shared_space):
    scoped = user_client(admin, "export-sheet-reader", features=["ipam"], read_groups=[shared_space["core"]])
    sheets, summary = _source_sheets(scoped)
    # No sheet of a topology vendor, of the other group or of a subnet out of scope.
    assert sheets == {"On-prem": ["192.0.2.0/24"]}
    assert {k: v for k, v in summary.items() if k.startswith("Subnets held by ")} == {"Subnets held by On-prem": "1"}
    assert _source_sheets(scoped, "?used_by=Meraki")[0] == {}
    assert _source_sheets(scoped, f"?group_id={shared_space['edge']}")[0] == {}


def test_export_lists_every_subnet_with_every_name(admin, address_space):
    subnets, summary = _export(admin)
    assert {"192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "192.168.10.0/24"} <= set(subnets)
    assert summary["Subnets in this export"] == str(len(subnets))
    assert summary["Inventory group"] == "All groups"
    assert (summary["Cloud CIDRs"], summary["Topology subnets"]) == ("Included", "Included")

    core = subnets["192.0.2.0/24"]
    assert core["Sources"] == "inventory" and core["Inventory groups"] == "export-core"
    assert core["Used by"] == "On-prem" and core["VLANs"] == "10"
    assert core["Gateways"] == "core-sw-01 (Vlan10)"
    # A host no subnet holds is counted, and gets no guessed /24.
    assert "100.64.9.0/24" not in subnets
    assert summary["Inferred subnets"] == "Left out" and int(summary["Hosts in no known subnet"]) >= 1
    assert (core["IP version"], core["Prefix length"], core["Total addresses"], core["Usable addresses"]) == (
        "4",
        "24",
        "256",
        "254",
    )
    assert (core["Allocated"], core["Available"], core["Inventory hosts"]) == ("1", "253", "1")
    defined = subnets["203.0.113.0/24"]
    assert defined["Sources"] == "local" and defined["Description"] == "Lab servers"
    assert defined["IPAM sources"] == "Plexus (Built-in)" and defined["Used by"] == "Plexus"
    # The overview previews three sites; the export names all five.
    users = subnets["192.168.10.0/24"]
    assert users["Topology sites"] == ", ".join(f"Branch-{n} (VLAN 10 Users)" for n in range(1, 6))
    assert users["Topology providers"] == "meraki" and users["VLANs"] == "10"
    assert users["Used by"] == "Meraki"
    # Five sites keep the same range local: a shared local range, no finding.
    assert (users["Reach"], users["Overlaps"]) == ("local at 5", "0")
    assert summary["Shared local ranges (not findings)"] == "1" and summary["Overlapping ranges"] == "0"
    overview = {s["subnet"]: s for s in admin.get("/api/ipam/overview").json()["subnets"]}
    assert len(overview["192.168.10.0/24"]["topology_sites_preview"]) == 3
    assert overview["192.168.10.0/24"]["topology_preview_truncated"] == 2


def test_export_takes_the_filters_of_the_overview(admin, address_space):
    subnets, summary = _export(admin, f"?group_id={address_space['edge']}&include_topology=false")
    # An inventory group: the subnets its hosts are in, and no other.
    assert set(subnets) == {"198.51.100.0/24"}
    assert summary["Inventory group"] == "export-edge"
    assert (summary["Cloud CIDRs"], summary["Topology subnets"]) == ("Included", "Left out")
    assert admin.get("/api/ipam/export?group_id=0").status_code == 400
    # The guessed subnets on request, named as such.
    guessed, guessed_summary = _export(admin, "?include_inferred=true")
    assert guessed["100.64.9.0/24"]["Used by"] == "On-prem (inferred)"
    assert guessed_summary["Inferred subnets"] == "Included"


def test_export_takes_the_source_picked(admin, address_space):
    # A topology vendor: the subnets it holds, and no other.
    meraki, summary = _export(admin, "?used_by=Meraki")
    assert set(meraki) == {"192.168.10.0/24"}
    assert summary["Source"] == "Meraki" and summary["Subnets in this export"] == "1"
    onprem, _ = _export(admin, "?used_by=On-prem&used_by_only=true")
    assert set(onprem) == {"192.0.2.0/24", "198.51.100.0/24"}
    _none, every = _export(admin)
    assert every["Source"] == "All sources"


def test_export_of_a_scoped_account_holds_its_subnets_only(admin, address_space):
    scoped = user_client(admin, "export-reader", features=["ipam"], read_groups=[address_space["core"]])
    subnets, summary = _export(scoped)
    assert set(subnets) == {"192.0.2.0/24"}
    assert subnets["192.0.2.0/24"]["Inventory groups"] == "export-core"
    assert (summary["Cloud CIDRs"], summary["Topology subnets"]) == ("Left out", "Left out")
    # Another group's name is not given away by asking for it.
    _other, other_summary = _export(scoped, f"?group_id={address_space['edge']}")
    assert other_summary["Inventory group"] == f"Group {address_space['edge']}"
    # Without the IPAM feature there is no export.
    plain = user_client(admin, "export-none", features=["inventory"])
    assert plain.get("/api/ipam/export").status_code == 403
