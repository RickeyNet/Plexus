"""Meraki hardware end of life: the end-of-sale / end-of-support status of
the organization inventory read by the collector, stored on the device node
and carried on the tracked device. A snapshot without it carries none.

No network: the Dashboard is an ``httpx.MockTransport``; the answer is shaped
like the example of the Dashboard API v1 OpenAPI specification, with an
invented organization, networks and devices.
"""

from __future__ import annotations

import asyncio
import copy

import httpx
import netcontrol.routes.software as software_routes
import pytest
import routes.database as db_module
from netcontrol.integrations.meraki import eox
from netcontrol.integrations.meraki.client import MerakiClient
from netcontrol.integrations.meraki.collector import collect_organization
from netcontrol.integrations.meraki.normalize import build_snapshot
from netcontrol.integrations.meraki.sample import build_sample_raw
from netcontrol.integrations.software.versions import snapshot_devices

import test_software
from mcp_helpers import user_client

api = test_software.api  # the shared sign-in fixture

_INVENTORY = [
    {
        "mac": "00:00:5e:00:53:01",
        "serial": "Q1",
        "name": "a-sw",
        "model": "MS120",
        "sku": "MS120-HW",
        "networkId": "N1",
        "orderNumber": "0000000",
        "claimedAt": "2018-02-11T00:00:00.090210Z",
        "licenseExpirationDate": "2030-05-02T10:52:44.012345Z",
        "tags": [],
        "productType": "switch",
        "countryCode": "US",
        "details": [],
        "eox": {"status": "endOfSale", "endOfSaleAt": "2031-07-29T02:00:00Z", "endOfSupportAt": "2032-07-29T02:00:00Z"},
    },
    # A device the Dashboard gives no status for (a Dashboard that ignored the filter).
    {"serial": "Q2", "model": "MS120", "networkId": "N1", "eox": {"status": None}},
    # Not in a collected network: kept by serial, used by no node.
    {"serial": "Q9", "model": "MR34", "networkId": None, "eox": {"status": "endOfSupport"}},
    {"serial": "Q8", "model": "MR34", "eox": {"status": "retired"}},
    {"serial": "Q7", "model": "MR34"},
    "not a row",
]


def _handler(*, inventory: httpx.Response | None, calls: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        calls.append(request)
        if path == "organizations/1/inventory/devices" and inventory is not None:
            return inventory
        if path == "organizations/1/firmware/upgrades":
            return httpx.Response(200, json=[])
        if path == "networks/N1/firmwareUpgrades":
            return httpx.Response(
                200,
                json={
                    "products": {
                        "switch": {
                            "currentVersion": {"shortName": "MS 17.1.1", "releaseType": "stable"},
                            "availableVersions": [],
                        }
                    }
                },
            )
        routes = {
            "organizations/1": {"id": "1", "name": "Example Org"},
            "organizations/1/networks": [{"id": "N1", "name": "Branch A", "productTypes": ["switch"]}],
            "organizations/1/devices": [
                {
                    "serial": serial,
                    "name": name,
                    "model": "MS120",
                    "networkId": "N1",
                    "productType": "switch",
                    "firmware": "switch-17-1-1",
                }
                for serial, name in (("Q1", "a-sw"), ("Q2", "b-sw"))
            ],
        }
        if path in routes:
            return httpx.Response(200, json=routes[path])
        return httpx.Response(404, json={"errors": ["n/a"]})

    return handler


async def _collect(inventory: httpx.Response | None) -> tuple[dict, list[httpx.Request]]:
    calls: list[httpx.Request] = []
    transport = httpx.MockTransport(_handler(inventory=inventory, calls=calls))
    async with MerakiClient("k", transport=transport, max_retries=0) as client:
        return await collect_organization(client, "1", {}), calls


def _paths(calls: list[httpx.Request]) -> list[str]:
    return [c.url.path.removeprefix("/api/v1/") for c in calls]


# ── Reading ──────────────────────────────────────────────────────────────────


def test_reduce_keeps_only_serial_and_a_known_status():
    kept = eox.reduce(_INVENTORY)
    assert [r["serial"] for r in kept] == ["Q1", "Q9"]
    assert set(kept[0]) == {"serial", "eox"}
    assert eox.reduce(None) == [] and eox.reduce({"errors": ["x"]}) == []
    assert eox.by_serial(kept) == {
        "Q1": {"status": "end_of_sale", "end_of_sale": "2031-07-29", "end_of_support": "2032-07-29"},
        "Q9": {"status": "end_of_support", "end_of_sale": "", "end_of_support": ""},
    }
    # A date that is not one is dropped, the status kept.
    odd = [{"serial": "Q3", "eox": {"status": "nearEndOfSupport", "endOfSupportAt": "soon"}}]
    assert eox.by_serial(odd)["Q3"] == {"status": "near_end_of_support", "end_of_sale": "", "end_of_support": ""}


@pytest.mark.asyncio
async def test_collection_reads_the_inventory_status_and_stores_it_on_the_node():
    raw, calls = await _collect(httpx.Response(200, json=_INVENTORY))
    request = next(c for c in calls if c.url.path.endswith("/organizations/1/inventory/devices"))
    assert request.url.params.get_list("eoxStatuses[]") == ["endOfSale", "endOfSupport", "nearEndOfSupport"]
    assert raw["errors"] == []
    # Only serial and status are kept: no order number, address or licence date.
    assert raw["org"]["inventory_eox"] == eox.reduce(_INVENTORY)
    assert "orderNumber" not in str(raw["org"]["inventory_eox"])

    snapshot = build_snapshot(raw)
    nodes = {n.get("serial"): n for n in snapshot["nodes"]}
    assert nodes["Q1"]["hardware_eox"] == {
        "status": "end_of_sale",
        "end_of_sale": "2031-07-29",
        "end_of_support": "2032-07-29",
    }
    section = next(s for s in nodes["Q1"]["sections"] if s["title"] == "Hardware end of life")
    assert "End of sale" in str(section) and "2032-07-29" in str(section)
    assert "hardware_eox" not in nodes["Q2"]
    assert not [s for s in nodes["Q2"]["sections"] if s["title"] == "Hardware end of life"]

    devices = {d["serial"]: d for d in snapshot_devices(snapshot, "meraki")}
    assert devices["Q1"]["hardware_eox"]["status"] == "end_of_sale"
    assert "hardware_eox" not in devices["Q2"]


@pytest.mark.asyncio
async def test_refused_inventory_read_is_an_info_warning_and_stops_nothing_else():
    raw, calls = await _collect(httpx.Response(403, json={"errors": ["forbidden"]}))
    assert [(e["status"], e.get("info")) for e in raw["errors"]] == [(403, True)]
    assert "inventory_eox" not in raw["org"]
    # The firmware status of the network is still read.
    assert "networks/N1/firmwareUpgrades" in _paths(calls)
    snapshot = build_snapshot(raw)
    assert all("hardware_eox" not in n for n in snapshot["nodes"])
    assert next(n for n in snapshot["nodes"] if n.get("serial") == "Q1")["firmware_status"]


@pytest.mark.asyncio
async def test_inventory_read_not_offered_is_no_warning():
    raw, _calls = await _collect(None)  # 404: an older Dashboard
    assert raw["errors"] == [] and "inventory_eox" not in raw["org"]


def test_sample_data_shows_each_status():
    snapshot = build_snapshot(build_sample_raw())
    found = {n["hardware_eox"]["status"] for n in snapshot["nodes"] if n.get("hardware_eox")}
    assert found == {"end_of_sale", "end_of_support", "near_end_of_support"}


# ── The tracked device ───────────────────────────────────────────────────────


def _tracked(monkeypatch, snapshot: dict) -> dict[str, dict]:
    async def fake_snapshots():
        return [(1, snapshot)]

    monkeypatch.setattr(software_routes, "latest_snapshots", fake_snapshots)
    asyncio.run(software_routes.refresh_software(notify=False))
    return {d["serial"]: d for d in asyncio.run(db_module.list_software_versions()) if d["source"] == "meraki"}


def test_tracked_device_carries_the_status_and_an_old_snapshot_carries_none(api, monkeypatch):
    snapshot = build_snapshot(build_sample_raw())
    flagged = next(
        n for n in snapshot["nodes"] if n.get("hardware_eox") and n["hardware_eox"]["status"] == "end_of_sale"
    )
    plain = next(n for n in snapshot["nodes"] if n.get("serial") and not n.get("hardware_eox") and n.get("model"))

    tracked = _tracked(monkeypatch, snapshot)
    row = tracked[flagged["serial"]]
    assert (row["eox_status"], row["eox_end_of_sale"], row["eox_end_of_support"]) == (
        "end_of_sale",
        "2026-03-31",
        "2031-03-31",
    )
    if plain["serial"] in tracked:
        assert tracked[plain["serial"]]["eox_status"] == ""

    # The overview a reader gets carries it on the device row.
    overview = api.get("/api/software/overview").json()
    served = next(d for d in overview["devices"] if d["serial"] == flagged["serial"])
    assert served["eox_status"] == "end_of_sale" and served["eox_end_of_support"] == "2031-03-31"

    # A snapshot collected before the status was read: the field is absent
    # from every node, and the tracked device ends with none.
    old = copy.deepcopy(snapshot)
    for node in old["nodes"]:
        node.pop("hardware_eox", None)
    row = _tracked(monkeypatch, old)[flagged["serial"]]
    assert (row["eox_status"], row["eox_end_of_sale"], row["eox_end_of_support"]) == ("", "", "")


def test_lifecycle_lists_each_status_within_the_callers_object_scope(api, monkeypatch):
    """Every status with its dates, no device without one, and a caller limited
    to an inventory group gets only the Meraki devices that are its hosts."""

    async def inventory() -> tuple[int, int, int]:
        mine = await db_module.create_group("eox-mine")
        other = await db_module.create_group("eox-other")
        return (
            mine,
            await db_module.add_host(mine, "eox-mine-sw", "192.0.2.10", "cisco_ios"),
            await db_module.add_host(other, "eox-other-sw", "192.0.2.11", "cisco_ios"),
        )

    group_id, mine_host, other_host = asyncio.run(inventory())

    def row(serial: str, status: str, host_id: int | None = None, source: str = "meraki") -> dict:
        return {
            "device_key": f"{source}:1:{serial}",
            "source": source,
            "org_ref": 1,
            "host_id": host_id,
            "name": serial.lower(),
            "model": "MS120",
            "serial": serial,
            "platform": "meraki-ms",
            "version": "15.21",
            "eox_status": status,
            "eox_end_of_sale": "2026-03-31" if status else "",
            "eox_end_of_support": "",
        }

    asyncio.run(
        db_module.replace_software_versions(
            [
                row("Q-SALE", "end_of_sale", mine_host),
                row("Q-NEAR", "near_end_of_support", other_host),
                row("Q-SUPPORT", "end_of_support"),
                row("Q-NONE", ""),
            ]
        )
    )
    path = "/api/lifecycle/vendor-status"
    listed = {d["serial"]: d for d in api.get(path).json()["devices"]}
    assert {serial: d["eox_status"] for serial, d in listed.items()} == {
        "Q-SALE": "end_of_sale",
        "Q-NEAR": "near_end_of_support",
        "Q-SUPPORT": "end_of_support",
    }
    assert (listed["Q-SALE"]["eox_end_of_sale"], listed["Q-SALE"]["eox_end_of_support"]) == ("2026-03-31", "")

    reader = user_client(api, "eox-scoped-reader", features=["lifecycle"], read_groups=[group_id])
    assert [d["serial"] for d in reader.get(path).json()["devices"]] == ["Q-SALE"]


def test_migration_adds_the_columns_and_runs_twice(api):
    import importlib

    migration = importlib.import_module("routes.migrations.0236_software_versions_hardware_eox")

    async def run() -> list[str]:
        db = await db_module.get_db()
        try:
            await migration.up(db)
            await migration.up(db)
            cursor = await db.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'software_versions'"
            )
            return [row["column_name"] for row in await cursor.fetchall()]
        finally:
            await db.close()

    assert {"eox_status", "eox_end_of_sale", "eox_end_of_support"} <= set(asyncio.run(run()))
