"""The IPAM subnet export: the rows of the workbook, and the route.

Every name and address below is invented test data.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import zipfile

import netcontrol.routes.ipam as ipam_routes
import pytest
import routes.database as db_module
from netcontrol import xlsx
from netcontrol.ipam_export import (
    MAX_NAMES,
    SUBNET_COLUMNS,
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


@pytest.mark.parametrize("count", [0, 1, 7])
def test_banded_workbook_opens_in_a_spreadsheet_library(count):
    openpyxl = pytest.importorskip("openpyxl")
    payload = subnets_workbook(_overview(count), generated_at="2026-01-01 00:00")
    book = openpyxl.load_workbook(io.BytesIO(payload))
    assert book.sheetnames == ["Subnets", "Summary"]
    subnets = book["Subnets"]
    assert subnets.max_row == count + 1 and subnets.freeze_panes == "A2" and subnets.auto_filter.ref
    ranges = [str(block.sqref) for block in subnets.conditional_formatting]
    assert ranges == ([f"A2:{xlsx.column_name(len(SUBNET_COLUMNS) - 1)}{count + 1}"] if count else [])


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
    assert list(book) == ["Subnets", "Summary"]
    assert xlsx_reader.banding(resp.content)["Summary"] is not None
    header, *rows = book["Subnets"]
    assert header[: len(SUBNET_COLUMNS)] == list(SUBNET_COLUMNS)
    by_subnet = {row[0]: dict(zip(header, [*row, *[""] * (len(header) - len(row))], strict=True)) for row in rows}
    return by_subnet, {row[0]: row[1] for row in book["Summary"][1:]}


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
