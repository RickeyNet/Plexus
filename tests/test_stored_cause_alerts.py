"""The down alert of a site, WAN uplink or WAN appliance with no inventory host
is stored when it has an outage cause: one notice, a page for unrestricted
users only, and the cause decided again once the link is back."""

from __future__ import annotations

import asyncio
import json

import netcontrol.routes.state as state
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol.integrations.cato import sample
from netcontrol.integrations.cato.normalize import build_snapshot as cato_snapshot

from mcp_helpers import admin_client, user_client
from test_alert_outage_cause import _snapshot as meraki_snapshot
from test_opnsense_wan_facts import _snapshot as opnsense_snapshot

T0 = "2026-01-01 00:00:00"
T1 = "2026-01-02 00:00:00"
T2 = "2026-01-02 00:10:00"
GROUP_ID = 951
UPS_ID = 9512


def _cato(up: bool) -> dict:
    """An account with one Socket site, connected or not."""
    pop = "Example PoP" if up else ""
    wan = sample._iface(
        "1", "WAN 01", pop=pop, ip="203.0.113.10", provider="Example Fibre", role="wan_1", up=100, down=100
    )
    socket = sample._socket("71", "delta-socket", "S-71", "X1500", connected=up, pop=pop, wans=[wan])
    site = sample._site(
        "71",
        "delta-site",
        status="connected" if up else "disconnected",
        pop=pop or None,
        city="Example City",
        devices=[socket],
    )
    return cato_snapshot(
        {
            "account": {"id": "1", "name": "Example"},
            "timestamp": "",
            "sites": [site],
            "errors": [],
            "options": {"include_users": False},
        }
    )


# provider, source, what goes down, snapshot up, snapshot down
CASES = [
    pytest.param("cato", 53, "site", _cato(True), _cato(False), id="cato-site"),
    pytest.param(
        "meraki",
        51,
        "uplink",
        meraki_snapshot(host_id=None),
        meraki_snapshot("failed", host_id=None),
        id="meraki-uplink",
    ),
    pytest.param(
        "opnsense", 54, "uplink", opnsense_snapshot(), opnsense_snapshot(second="down"), id="opnsense-gateway"
    ),
]


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


@pytest.fixture
def notices(admin, monkeypatch):
    """The notices of availability alerts (after the app set its own hooks)."""
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        if str(event.get("metric") or "").startswith("topology "):
            events.append(event)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _capture)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _capture)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", None)
    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    return events


async def _add_ups_on_battery(provider: str, org_ref: int) -> None:
    """A UPS at the Geolocation site named as the source names its site."""
    (name, *_) = [r["site"] for r in await db.list_topology_entity_states(provider, org_ref) if r["site"]]
    conn = await db.get_db()
    try:
        await conn.execute(f"INSERT INTO inventory_groups (id, name) VALUES ({GROUP_ID}, 'Power')")
        await conn.execute("INSERT INTO geo_sites (id, name) VALUES (951, ?)", (name.upper(),))
        await conn.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, site_id) "
            f"VALUES ({UPS_ID}, {GROUP_ID}, 'delta-ups.example.com', '192.0.2.52', 'apc_ups', 951)"
        )
        await conn.commit()
    finally:
        await conn.close()
    await db.create_monitoring_alert(
        host_id=UPS_ID, poll_id=None, alert_type="status", metric="ups_on_battery", message="UPS on battery"
    )


async def _topology_alerts() -> list[dict]:
    return [a for a in await db.get_monitoring_alerts() if str(a["metric"]).startswith("topology ")]


@pytest.mark.parametrize(("provider", "org_ref", "kind", "up", "down"), CASES)
def test_the_alert_is_stored_and_its_cause_decided_again(admin, notices, provider, org_ref, kind, up, down):
    async def go_down() -> dict:
        await tracking.record_snapshot_states(provider, org_ref, up, now=T0)
        await tracking.record_snapshot_states(provider, org_ref, down, now=T1)
        (alert,) = await _topology_alerts()
        return alert

    alert = asyncio.run(go_down())
    assert alert["host_id"] is None and alert["subject_kind"] == "entity"
    assert alert["metric"] == f"topology {kind}"
    earlier = json.loads(alert["outage_cause"])
    assert earlier["cause"] and earlier["confidence"] and earlier["evidence"]
    (notice,) = notices
    assert notice["outage_cause"] == earlier

    page = admin.get(f"/api/monitoring/alerts/{alert['id']}")
    assert page.status_code == 200, page.text
    assert json.loads(page.json()["alert"]["outage_cause"]) == earlier

    async def come_back() -> dict:
        await _add_ups_on_battery(provider, org_ref)
        await tracking.record_snapshot_states(provider, org_ref, up, now=T2)
        (found,) = await _topology_alerts()
        return found

    back = asyncio.run(come_back())
    assert back["id"] == alert["id"] and back["acknowledged"] and back["cleared_at"]
    later = json.loads(back["outage_cause"])
    assert later["cause"] == "power" and later["thought_at_the_time"] == earlier
    assert len(notices) == 1  # no recovery notice, none for the re-check

    scoped = user_client(admin, "power-reader", features=["monitoring"], read_groups=[GROUP_ID])
    assert scoped.get(f"/api/monitoring/alerts/{alert['id']}").status_code == 404
    listed = scoped.get("/api/monitoring/alerts")
    assert listed.status_code == 200
    assert str(alert["subject_name"]) not in listed.text


async def test_an_alert_without_a_cause_stays_a_notification(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    async def _none(*args, **kwargs) -> dict:
        return {}

    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    monkeypatch.setattr(tracking.alert_outage_cause, "causes", _none)
    await tracking.record_snapshot_states("meraki", 51, meraki_snapshot(host_id=None), now=T0)
    await tracking.record_snapshot_states("meraki", 51, meraki_snapshot("failed", host_id=None), now=T1)
    assert len(events) == 1 and not await _topology_alerts()
