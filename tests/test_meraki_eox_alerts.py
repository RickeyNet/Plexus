"""Meraki hardware end of support as software alerts: off until turned on,
once per device, not for what is not monitored, and closed when the status
clears, the device goes away or the setting is turned off.

No network: the collection is built from an invented payload.
"""

from __future__ import annotations

import asyncio

import netcontrol.routes.software as software_routes
import netcontrol.routes.software_firmware as firmware_routes
import netcontrol.routes.software_hardware as hardware_routes
import routes.database as db_module
from netcontrol.integrations.meraki.normalize import build_snapshot

import test_software

api = test_software.api  # the shared sign-in fixture

SETTING = "meraki_eox_alerts_enabled"


def _snapshot(
    status: str | None = "endOfSupport",
    *,
    read: bool = True,
    present: bool = True,
    version: str = "17-1-1",
    host_id: int | None = None,
) -> dict:
    rows = [{"serial": "Q1", "eox": {"status": status, "endOfSupportAt": "2026-01-31T00:00:00Z"}}] if status else []
    device = {
        "serial": "Q1",
        "name": "a-sw",
        "model": "MS120",
        "networkId": "N1",
        "productType": "switch",
        "firmware": f"switch-{version}",
    }
    snapshot = build_snapshot(
        {
            "organization": {"id": "1", "name": "Example Org"},
            "networks": [{"id": "N1", "name": "Branch A", "productTypes": ["switch"]}],
            "devices": [device] if present else [],
            "org": {"inventory_eox": rows} if read else {},
            "networks_detail": {},
            "devices_detail": {},
        }
    )
    if host_id:
        for node in snapshot["nodes"]:
            if node.get("serial") == "Q1":
                node["inventory"] = {"host_id": host_id}
    return snapshot


def _refresh(monkeypatch, snapshot: dict) -> list[dict]:
    """One software refresh over ``snapshot``; every hardware alert."""

    async def _latest():
        return [(1, snapshot)]

    for module in (software_routes, firmware_routes, hardware_routes):
        monkeypatch.setattr(module, "latest_snapshots", _latest)

    async def _run() -> list[dict]:
        await software_routes.refresh_software(notify=False)
        alerts = await db_module.list_software_alerts(include_resolved=True, limit=100)
        return [a for a in alerts if a["advisory_id"].startswith("hardware:")]

    return asyncio.run(_run())


def _open(alerts: list[dict]) -> list[dict]:
    return [a for a in alerts if not a.get("resolved_at")]


def _turn(api, on: bool) -> None:
    assert api.put("/api/software/settings", json={SETTING: on}).status_code == 200


def test_off_by_default(api, monkeypatch):
    assert _refresh(monkeypatch, _snapshot()) == []


def test_raised_once_across_collections_and_firmware_changes(api, monkeypatch):
    _turn(api, True)
    [first] = _refresh(monkeypatch, _snapshot())
    assert first["severity"] == "high" and not first["resolved_at"]
    for snapshot in (_snapshot(), _snapshot(version="17-2-0")):
        [again] = _refresh(monkeypatch, snapshot)
        assert (again["id"], again["first_seen"], again["resolved_at"]) == (first["id"], first["first_seen"], "")


def test_end_of_sale_and_near_end_of_support_raise_nothing(api, monkeypatch):
    _turn(api, True)
    assert _refresh(monkeypatch, _snapshot("endOfSale")) == []
    assert _refresh(monkeypatch, _snapshot("nearEndOfSupport")) == []


def test_closes_when_the_status_clears_or_the_device_goes(api, monkeypatch):
    _turn(api, True)
    for gone in (_snapshot(None), _snapshot(present=False)):
        assert len(_open(_refresh(monkeypatch, _snapshot()))) == 1
        assert _open(_refresh(monkeypatch, gone)) == []


def test_unread_status_leaves_the_alert_open(api, monkeypatch):
    _turn(api, True)
    assert len(_open(_refresh(monkeypatch, _snapshot()))) == 1
    assert len(_open(_refresh(monkeypatch, _snapshot(read=False)))) == 1


def test_turning_the_setting_off_closes_at_once(api, monkeypatch):
    _turn(api, True)
    assert len(_open(_refresh(monkeypatch, _snapshot()))) == 1
    _turn(api, False)
    assert _open(asyncio.run(db_module.list_software_alerts(limit=100))) == []


def test_device_covered_by_a_not_monitored_rule(api, monkeypatch):
    _turn(api, True)
    assert len(_open(_refresh(monkeypatch, _snapshot()))) == 1
    asyncio.run(db_module.create_topology_monitoring_rule(name_contains="a-sw"))
    assert _open(_refresh(monkeypatch, _snapshot())) == []


def test_inventory_group_that_is_not_monitored(api, monkeypatch):
    test_software._seed_hosts()
    _turn(api, True)
    assert len(_open(_refresh(monkeypatch, _snapshot(host_id=9001)))) == 1
    asyncio.run(db_module.set_group_monitoring_mode(907, "off"))
    assert _open(_refresh(monkeypatch, _snapshot(host_id=9001))) == []
