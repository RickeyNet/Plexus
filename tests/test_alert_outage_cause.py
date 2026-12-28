"""The likely outage cause on a Meraki availability alert: kept with the
alert, part of its notice, and never at the alert's expense."""

from __future__ import annotations

import asyncio
import json

import netcontrol.alert_outage_cause as outage
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol.integrations.meraki.normalize import build_snapshot
from netcontrol.routes.notification_channels import notice_lines, outage_cause_of
from routes.db import monitoring as db_monitoring

T0 = "2026-01-01 00:00:00"
T1 = "2026-01-02 00:00:00"
HOST_ID = 9411
SERIAL = "Q2XX-0001"
SPARE = "Q2XX-0002"
SWITCH = "Q2SW-0001"


def _snapshot(wan2: str = "active", host_id: int | None = HOST_ID, *, status: str = "online", spare: str = "") -> dict:
    """One site with two WANs, ``wan2`` in the given Meraki status, its
    appliance in ``status``, a switch, and with ``spare`` a second appliance
    in that status."""
    serials = [(SERIAL, "appliance"), (SWITCH, "switch")] + ([(SPARE, "appliance")] if spare else [])
    snapshot = build_snapshot(
        {
            "organization": {"id": "1", "name": "Example"},
            "networks": [{"id": "N_1", "name": "Branch"}],
            "devices": [{"serial": s, "name": s, "networkId": "N_1", "productType": kind} for s, kind in serials],
            "org": {
                "uplink_statuses": [
                    {
                        "serial": SERIAL,
                        "networkId": "N_1",
                        "uplinks": [
                            {"interface": "wan1", "status": "active", "publicIp": "198.51.100.10"},
                            {"interface": "wan2", "status": wan2, "publicIp": "203.0.113.10"},
                        ],
                    }
                ]
            },
        }
    )
    nodes = {n["id"]: n for n in snapshot["nodes"]}
    nodes[f"d:{SERIAL}"]["status"] = status
    nodes[f"d:{SWITCH}"]["status"] = status
    if spare:
        nodes[f"d:{SPARE}"]["status"] = spare
    if host_id:
        nodes[f"d:{SERIAL}"]["inventory"] = {"host_id": host_id}
    return snapshot


@pytest.fixture
def notices(monkeypatch):
    """The notices of new alerts, with and without an inventory host."""
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _capture)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", None)
    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    return events


async def _add_host() -> None:
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (941, 'Edge')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) "
            f"VALUES ({HOST_ID}, 941, 'branch-mx.example.com', '192.0.2.41', 'meraki')"
        )
        await db.commit()
    finally:
        await db.close()


async def _go_from(before: dict, after: dict) -> None:
    await tracking.record_snapshot_states("meraki", 41, before, now=T0)
    await tracking.record_snapshot_states("meraki", 41, after, now=T1)


async def _darken() -> None:
    """The appliance, matched to an inventory host, stops reporting."""
    await _add_host()
    await _go_from(_snapshot(), _snapshot(status="offline"))


async def _appliance_alert() -> dict:
    alerts = await db_module.get_monitoring_alerts(host_id=HOST_ID)
    (alert,) = [a for a in alerts if a["metric"] == "topology device"]
    return alert


def _notice(notices: list[dict], metric: str) -> dict:
    (notice,) = [n for n in notices if n["metric"] == metric and SWITCH not in n["dedup_key"]]
    return notice


async def test_appliance_alert_keeps_the_cause_and_its_notice_carries_it(notices):
    await _darken()
    stored = json.loads((await _appliance_alert())["outage_cause"])
    assert stored["cause"] == "unknown" and stored["confidence"] == "low" and stored["evidence"]
    notice = _notice(notices, "topology device")
    assert notice["outage_cause"] == stored
    assert "Likely cause: Unknown" in "\n".join(notice_lines(notice))


async def test_uplink_notice_carries_the_cause(notices):
    await _go_from(_snapshot(), _snapshot("failed"))
    notice = _notice(notices, "topology uplink")
    assert notice["outage_cause"]["cause"] == "isp_link_down"
    assert "Likely cause: ISP link down" in "\n".join(notice_lines(notice))


@pytest.mark.parametrize(
    ("serial", "spare", "expected"),
    [(SERIAL, "", True), (SERIAL, "offline", True), (SERIAL, "online", False), (SWITCH, "", False)],
)
async def test_which_device_alerts_get_the_cause_of_the_site(serial, spare, expected):
    """Not a switch, and not an appliance whose standby partner still works."""
    down = {"provider": "meraki", "org_ref": 41, "entity_type": "device", "entity_id": f"d:{serial}"}
    found = await outage.causes([{**down, "new_state": "down"}], _snapshot(status="offline", spare=spare))
    assert bool(found) is expected


async def test_failure_to_decide_leaves_the_alert_unchanged(notices, monkeypatch):
    def _fail(*_args, **_kwargs):
        raise RuntimeError("broken")

    monkeypatch.setattr(outage, "likely_cause", _fail)
    await _darken()
    alert = await _appliance_alert()
    assert alert["outage_cause"] is None and alert["severity"] == "critical"
    assert "outage_cause" not in _notice(notices, "topology device")


async def test_a_reading_that_hangs_does_not_hold_the_alert(notices, monkeypatch):
    async def _hang(*_args):
        await asyncio.sleep(60)

    monkeypatch.setattr(outage, "_reader", lambda _provider: _hang)
    monkeypatch.setattr(outage, "BUDGET_SECONDS", 0.05)
    await _darken()
    assert (await _appliance_alert())["outage_cause"] is None
    assert "outage_cause" not in _notice(notices, "topology device")


async def test_alert_without_a_cause_still_opens_and_keeps_one_once_known(notices):
    await _add_host()
    cause = {"cause": "vpn", "confidence": "low", "evidence": ["The tunnel to hub is down."]}

    async def _raise(**more) -> int:
        return await db_module.create_monitoring_alert(
            HOST_ID, None, "topology_availability", "topology site", "down", dedup_key="topo:test", **more
        )

    alert_id = await _raise()
    alert = await db_module.get_monitoring_alert(alert_id)
    assert alert["outage_cause"] is None and outage_cause_of(notices[0]) is None
    assert await _raise(outage_cause=cause) == alert_id
    assert await _raise() == alert_id  # none this time: the kept one stays
    alert = await db_module.get_monitoring_alert(alert_id)
    assert outage_cause_of(alert)["evidence"] == cause["evidence"]


@pytest.mark.parametrize("stored", [None, "", "not json", "[]", '{"cause": "vpn"}'])
def test_unusable_stored_cause_is_left_out(stored):
    assert outage_cause_of({"outage_cause": stored}) is None
