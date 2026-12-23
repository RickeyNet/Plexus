"""Meraki firmware status findings: read from the firmware upgrade endpoints,
turned into software alerts (behind the latest stable release, a beta or
candidate release, an upgrade scheduled) and resolved when the network
catches up. A key without access to firmware status is a collection warning.

No network: the Dashboard is an ``httpx.MockTransport``; organizations,
networks and devices are invented.
"""

from __future__ import annotations

import asyncio

import httpx
import netcontrol.routes.software as software_routes
import netcontrol.routes.software_firmware as firmware_routes
import pytest
import routes.database as db_module
from netcontrol.integrations.meraki import firmware
from netcontrol.integrations.meraki.client import MerakiClient
from netcontrol.integrations.meraki.collector import collect_organization
from netcontrol.integrations.meraki.normalize import build_snapshot
from netcontrol.integrations.software.firmware_findings import firmware_advisories

import test_software

api = test_software.api  # the shared sign-in fixture


def _rel(name: str, kind: str = "stable") -> dict:
    return {"id": name, "shortName": name, "releaseType": kind}


def _product(current: str, available: list[tuple[str, str]], kind: str = "stable", upcoming: dict | None = None):
    return {
        "currentVersion": _rel(current, kind),
        "availableVersions": [_rel(v, k) for v, k in available],
        "nextUpgrade": upcoming or {},
    }


def _payload(**products: dict) -> dict:
    return {"upgradeWindow": {"dayOfWeek": "sun"}, "products": products}


# ── Status ───────────────────────────────────────────────────────────────────


def test_status_behind_latest_stable_counts_trains():
    two = _payload(switch=_product("MS 15.21.1", [("MS 16.2", "stable"), ("MS 17.1.4", "stable"), ("MS 17.2", "beta")]))
    status = firmware.device_status(two, [], "N1", "switch")
    assert status["behind"] and status["latest_stable"] == "17.1.4" and status["trains_behind"] == 2
    one = _payload(switch=_product("MS 17.1.1", [("MS 17.1.4", "stable")]))
    status = firmware.device_status(one, [], "N1", "switch")
    assert status["behind"] and status["trains_behind"] == 0
    assert firmware.device_status(_payload(), [], "N1", "switch") == {}


def test_status_current_is_latest_stable_is_not_behind():
    status = firmware.device_status(
        _payload(wireless=_product("MR 30.5", [("MR 30.4", "stable")])), [], "N1", "wireless"
    )
    assert not status["behind"] and status["latest_stable"] == "30.5"


def test_status_schedule_from_network_or_organization_list():
    upcoming = {"time": "2026-12-30T02:00:00Z", "toVersion": _rel("MX 18.2.12")}
    status = firmware.device_status(
        _payload(appliance=_product("MX 18.2.11", [], upcoming=upcoming)), [], "N1", "appliance"
    )
    assert status["next_upgrade"] == {"time": "2026-12-30T02:00:00Z", "to": "18.2.12"}
    org = [
        {"status": "Completed", "productTypes": ["appliance"], "network": {"id": "N1"}, "toVersion": _rel("MX 1.1")},
        {
            "status": "Scheduled",
            "time": "2027-01-02T00:00:00Z",
            "productTypes": ["appliance"],
            "network": {"id": "N1"},
            "toVersion": _rel("MX 18.2.12"),
        },
        {"status": "Scheduled", "productTypes": ["appliance"], "network": {"id": "N2"}, "toVersion": _rel("MX 9.9")},
    ]
    status = firmware.device_status(_payload(appliance=_product("MX 18.2.11", [])), org, "N1", "appliance")
    assert status["next_upgrade"] == {"time": "2027-01-02T00:00:00Z", "to": "18.2.12"}
    # Only the organization list knows the network: the schedule alone.
    assert firmware.device_status(None, org, "N1", "appliance") == {"next_upgrade": status["next_upgrade"]}


def test_status_schedule_open_state_spellings():
    for spelling in ("In Progress", "in_progress", "IN-PROGRESS", "started", "Pending"):
        org = [
            {
                "status": spelling,
                "time": "2027-01-02T00:00:00Z",
                "productTypes": ["appliance"],
                "network": {"id": "N1"},
                "toVersion": _rel("MX 18.2.12"),
            }
        ]
        assert firmware.device_status(None, org, "N1", "appliance")["next_upgrade"]["to"] == "18.2.12", spelling
    done = [{"status": "Canceled", "productTypes": ["appliance"], "network": {"id": "N1"}, "toVersion": _rel("MX 1.1")}]
    assert firmware.device_status(None, done, "N1", "appliance") == {}


def test_findings_one_per_condition():
    device = {"device_key": "meraki:1:Q1", "name": "branch-sw", "platform": "meraki-ms", "version": "15.21.1"}
    behind = {
        "current": "15.21.1",
        "release_type": "stable",
        "latest_stable": "17.1.4",
        "behind": True,
        "trains_behind": 2,
        "next_upgrade": {},
    }
    found = firmware_advisories([{**device, "firmware_status": behind}])
    assert [a["advisory_id"].split(":")[1] for a in found] == ["behind"]
    assert found[0]["severity"] == "low" and found[0]["device_keys"] == ["meraki:1:Q1"]
    beta = {**behind, "behind": False, "release_type": "beta", "next_upgrade": {"time": "t", "to": "17.1.4"}}
    found = firmware_advisories([{**device, "firmware_status": beta}])
    assert {a["advisory_id"].split(":")[1] for a in found} == {"prerelease", "scheduled"}
    assert {a["severity"] for a in found} == {"info"}
    clean = {
        "current": "17.1.4",
        "release_type": "stable",
        "latest_stable": "17.1.4",
        "behind": False,
        "trains_behind": 0,
        "next_upgrade": {},
    }
    assert firmware_advisories([{**device, "firmware_status": clean}]) == []


# ── Collection ───────────────────────────────────────────────────────────────


def _handler(*, refuse: bool, calls: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        calls.append(path)
        if path.endswith(("firmware/upgrades", "firmwareUpgrades")):
            if refuse:
                return httpx.Response(403, json={"errors": ["forbidden"]})
            if path.startswith("organizations/"):
                return httpx.Response(
                    200,
                    json=[
                        {
                            "status": "Scheduled",
                            "productTypes": ["switch"],
                            "network": {"id": "N1"},
                            "toVersion": _rel("MS 17.1.4"),
                        }
                    ],
                )
            return httpx.Response(200, json=_payload(switch=_product("MS 17.1.1", [("MS 17.1.4", "stable")])))
        routes = {
            "organizations/1": {"id": "1", "name": "Example Org"},
            "organizations/1/networks": [
                {"id": "N1", "name": "Branch A", "productTypes": ["switch"]},
                {"id": "N2", "name": "Branch B", "productTypes": ["switch"]},
            ],
            "organizations/1/devices": [
                {
                    "serial": "Q1",
                    "name": "a-sw",
                    "model": "MS120",
                    "networkId": "N1",
                    "productType": "switch",
                    "firmware": "switch-17-1-1",
                },
                {
                    "serial": "Q2",
                    "name": "b-sw",
                    "model": "MS120",
                    "networkId": "N2",
                    "productType": "switch",
                    "firmware": "switch-17-1-1",
                },
            ],
        }
        if path in routes:
            return httpx.Response(200, json=routes[path])
        return httpx.Response(404, json={"errors": ["n/a"]})

    return handler


@pytest.mark.asyncio
async def test_collection_reads_both_endpoints_and_stores_the_status():
    calls: list[str] = []
    async with MerakiClient(
        "k", transport=httpx.MockTransport(_handler(refuse=False, calls=calls)), max_retries=0
    ) as client:
        raw = await collect_organization(client, "1", {})
    assert "organizations/1/firmware/upgrades" in calls
    assert "networks/N2/firmwareUpgrades" in calls
    assert not [c for c in calls if c.startswith("networks/") and c.endswith("firmware/upgrades")]
    assert raw["org"]["firmware_upgrades"][0]["network"]["id"] == "N1"
    assert raw["networks_detail"]["N1"]["firmware_upgrades"]["products"]["switch"]
    assert raw["errors"] == []
    snapshot = build_snapshot(raw)
    node = next(n for n in snapshot["nodes"] if n.get("serial") == "Q1")
    assert node["firmware_status"]["behind"] is True
    assert any(s["title"] == "Firmware status" for s in node["sections"])


@pytest.mark.asyncio
async def test_refused_firmware_read_is_one_info_warning_not_a_failure():
    calls: list[str] = []
    async with MerakiClient(
        "k", transport=httpx.MockTransport(_handler(refuse=True, calls=calls)), max_retries=0
    ) as client:
        raw = await collect_organization(client, "1", {})
    assert [e["status"] for e in raw["errors"]] == [403]
    assert raw["errors"][0]["info"] is True
    # The refused organization read stops the per-network reads.
    assert not [c for c in calls if c.startswith("networks/") and c.endswith("firmwareUpgrades")]
    snapshot = build_snapshot(raw)
    assert all("firmware_status" not in n for n in snapshot["nodes"])
    assert len(snapshot["nodes"]) >= 2


# ── Alerts ───────────────────────────────────────────────────────────────────


def _snapshot(version: str, status_args: dict) -> dict:
    raw = {
        "organization": {"id": "1", "name": "Example Org"},
        "networks": [{"id": "N1", "name": "Branch A", "productTypes": ["switch"]}],
        "devices": [
            {
                "serial": "Q1",
                "name": "a-sw",
                "model": "MS120",
                "networkId": "N1",
                "productType": "switch",
                "firmware": f"switch-{version.replace('.', '-')}",
            }
        ],
        "org": {},
        "networks_detail": {"N1": {"firmware_upgrades": _payload(switch=_product(**status_args))}},
        "devices_detail": {"Q1": {}},
    }
    return build_snapshot(raw)


def _refresh(monkeypatch, snapshot: dict) -> list[dict]:
    async def _latest():
        return [(1, snapshot)]

    monkeypatch.setattr(software_routes, "latest_snapshots", _latest)
    monkeypatch.setattr(firmware_routes, "latest_snapshots", _latest)

    async def _run() -> list[dict]:
        await db_module.replace_software_versions(await software_routes.collect_software_entries())
        await firmware_routes.sync_firmware_advisories()
        await software_routes.evaluate_software_alerts(notify=False)
        return await db_module.list_software_alerts(include_resolved=True, limit=100)

    return asyncio.run(_run())


def _kinds(alerts: list[dict], *, open_only: bool) -> set[str]:
    return {
        a["advisory_id"].split(":")[1]
        for a in alerts
        if a["advisory_id"].startswith("firmware:") and (not open_only or not a.get("resolved_at"))
    }


def test_findings_raise_alerts_and_resolve_when_the_network_catches_up(api, monkeypatch):
    behind = _snapshot("17.1.1", {"current": "MS 17.1.1", "available": [("MS 17.1.4", "stable")]})
    assert _kinds(_refresh(monkeypatch, behind), open_only=True) == {"behind"}

    beta = _snapshot(
        "17.2.0",
        {
            "current": "MS 17.2.0",
            "available": [("MS 17.1.4", "stable")],
            "kind": "beta",
            "upcoming": {"time": "2027-01-02T00:00:00Z", "toVersion": _rel("MS 17.2.1")},
        },
    )
    alerts = _refresh(monkeypatch, beta)
    assert _kinds(alerts, open_only=True) == {"prerelease", "scheduled"}
    assert not [a for a in alerts if a["advisory_id"].startswith("firmware:behind") and not a.get("resolved_at")]

    caught_up = _snapshot("17.1.4", {"current": "MS 17.1.4", "available": [("MS 17.1.4", "stable")]})
    alerts = _refresh(monkeypatch, caught_up)
    assert _kinds(alerts, open_only=True) == set()
    assert _kinds(alerts, open_only=False) >= {"behind", "prerelease", "scheduled"}


def test_snapshot_without_firmware_status_raises_nothing(api, monkeypatch):
    snapshot = _snapshot("17.1.1", {"current": "MS 17.1.1", "available": []})
    snapshot["nodes"][0].pop("firmware_status", None)
    assert _kinds(_refresh(monkeypatch, snapshot), open_only=False) == set()


def test_sample_data_shows_each_finding():
    from netcontrol.integrations.meraki.sample import build_sample_raw

    snapshot = build_snapshot(build_sample_raw())
    nodes = [
        dict(n, device_key=f"meraki:1:{n['serial']}", name=n["label"])
        for n in snapshot["nodes"]
        if n.get("firmware_status")
    ]
    devices = [dict(n, platform="meraki", version=n["firmware_status"]["current"]) for n in nodes]
    assert {a["advisory_id"].split(":")[1] for a in firmware_advisories(devices)} == {
        "behind",
        "prerelease",
        "scheduled",
    }


@pytest.mark.asyncio
async def test_firmware_status_switched_off_makes_no_firmware_request():
    calls: list[str] = []
    async with MerakiClient(
        "k", transport=httpx.MockTransport(_handler(refuse=False, calls=calls)), max_retries=0
    ) as client:
        raw = await collect_organization(client, "1", {}, firmware_status=False)
    assert not [c for c in calls if "firmware" in c.lower()]
    assert "firmware_upgrades" not in raw["org"]
    assert all("firmware_upgrades" not in d for d in raw["networks_detail"].values())
    assert raw["errors"] == []
