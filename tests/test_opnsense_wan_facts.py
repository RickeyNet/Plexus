"""An OPNsense firewall's WAN facts from a stored snapshot, and the outage
cause its gateway alerts carry from them."""

from __future__ import annotations

import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol.integrations.opnsense.normalize import build_snapshot
from netcontrol.integrations.opnsense.wan_facts import read_sites_wan_facts, sites_wan_facts
from netcontrol.wan_facts import WanSample
from routes.db import monitoring as db_monitoring

SITE = "opnsense:example-fw"
FIBRE = "Example Fibre"
HOST = 9700


def _at(minutes: int) -> str:
    return f"2026-01-01 12:{minutes:02d}:00"


def _gateway(name: str, address: str, status: str = "none", loss: str = "0.0 %", delay: str = "5.0 ms") -> dict:
    return {"name": name, "address": address, "status": status, "loss": loss, "delay": delay, "stddev": "0.1 ms"}


def _snapshot(minutes: int = 0, *, first: str = "none", second: str = "none") -> dict:
    """A firewall with two gateways, on the interfaces "Fibre" and "Cable"."""
    readings = {
        "none": {},
        "loss": {"status": "loss", "loss": "20.0 %", "delay": "40.0 ms"},
        "down": {"status": "down", "loss": "100.0 %", "delay": "0.0 ms"},
    }
    snapshot = build_snapshot(
        {
            "system": {"name": "example-fw"},
            "interfaces": [
                {"identifier": "wan", "description": "Fibre", "device": "igb0", "gateways": ["203.0.113.1"]},
                {"identifier": "opt1", "description": "Cable", "device": "igb1", "gateways": ["198.51.100.1"]},
            ],
            "gateways": [
                _gateway("WAN_GW", "203.0.113.1", **readings[first]),
                _gateway("WAN2_GW", "198.51.100.1", **readings[second]),
            ],
        }
    )
    snapshot["generated_at"] = _at(minutes)
    return snapshot


@pytest.fixture
def notices(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _capture)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", None)
    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    return events


async def _causes(notices: list[dict], after: dict) -> list[dict]:
    await tracking.record_snapshot_states("opnsense", 44, _snapshot(0), now=_at(0))
    await tracking.record_snapshot_states("opnsense", 44, after, now=_at(5))
    return [n["outage_cause"] for n in notices if n.get("outage_cause")]


def test_gateways_are_read_and_the_rest_stays_unknown():
    site = sites_wan_facts(_snapshot(second="loss"), [SITE])[SITE]
    first, second = site.uplinks
    assert (first.name, first.state, first.public_ip, first.loss_pct, first.latency_ms) == (
        "WAN_GW", "up", "203.0.113.1", 0.0, 5.0)
    assert (second.name, second.state, second.loss_pct, second.latency_ms) == ("WAN2_GW", "degraded", 20.0, 40.0)
    assert (second.isp, second.measured_at) == (None, _at(0))
    assert second.samples == [WanSample(_at(0), 20.0, 40.0)]
    assert (site.address, site.lat, site.lng, site.power) == (None, None, None, [])
    assert site.edge_online is True


async def test_one_gateway_down_of_two_names_the_isp_link(notices):
    (cause,) = await _causes(notices, _snapshot(5, second="down"))
    assert cause["cause"] == "isp_link_down"
    assert any(line.startswith("WAN2_GW") and line.endswith("is down.") for line in cause["evidence"])
    assert "WAN_GW works." in cause["evidence"]


async def test_a_degraded_gateway_lowers_how_sure_the_cause_is(notices):
    (cause,) = await _causes(notices, _snapshot(5, first="loss", second="down"))
    assert cause["cause"] == "isp_link_down"
    assert cause["confidence"] != "high"
    assert any("WAN_GW reads as degraded." in line for line in cause["evidence"])
    assert any("20% of its packets" in line for line in cause["evidence"])


async def test_a_firewall_with_no_site_record_has_no_location():
    """No inventory host, so no Geolocation site and no circuit."""
    site = (await read_sites_wan_facts(44, _snapshot(second="down"), [SITE]))[SITE]
    assert (site.address, site.lat, site.lng) == (None, None, None)
    assert [u.state for u in site.uplinks] == ["up", "down"]


async def test_the_site_and_circuit_records_give_location_and_isp(monkeypatch):
    async def listed(**_kwargs):
        # The circuit names the interface, not the gateway.
        return [{"provider_name": FIBRE, "terminations": [{"host_id": HOST, "interface_name": "Cable"}]}]

    monkeypatch.setattr(db_module, "list_circuits", listed)
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (970, 'firewalls')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, source_provider, source_org_ref,"
            " source_device_id) VALUES (?, 970, 'example-fw', '192.0.2.1', 'opnsense', 44, 'd:example-fw')",
            (HOST,),
        )
        await db.execute(
            "INSERT INTO geo_sites (id, name, address, lat, lng) VALUES (970, 'Branch', '1 Example Road', 10.0, 20.0)"
        )
        await db.execute("INSERT INTO geo_floors (id, site_id, name) VALUES (970, 970, 'Ground')")
        await db.execute("INSERT INTO geo_placements (floor_id, host_id) VALUES (970, ?)", (HOST,))
        await db.commit()
    finally:
        await db.close()

    site = (await read_sites_wan_facts(44, _snapshot(), [SITE]))[SITE]
    assert (site.address, site.lat, site.lng) == ("1 Example Road", 10.0, 20.0)
    assert (site.uplinks[1].isp, site.uplinks[1].isp_source) == (FIBRE, "circuit")
    assert site.uplinks[0].isp is None


@pytest.mark.parametrize(
    ("readings", "rose"),
    [
        # Normal, then two raised readings shortly before the drop.
        ([(0, "none"), (35, "loss"), (45, "loss")], True),
        # The same loss all along.
        ([(0, "loss"), (35, "loss"), (45, "loss")], False),
        # One raised reading only.
        ([(0, "none"), (45, "loss")], False),
        # The two readings are too far apart.
        ([(0, "none"), (5, "loss"), (45, "loss")], False),
    ],
)
async def test_stored_readings_show_loss_that_rose_before_the_drop(notices, readings, rose):
    for minutes, state in readings:
        await tracking.record_snapshot_states("opnsense", 44, _snapshot(minutes, second=state), now=_at(minutes))
    await tracking.record_snapshot_states("opnsense", 44, _snapshot(50, second="down"), now=_at(50))
    (cause,) = [n["outage_cause"] for n in notices if n.get("outage_cause")]
    assert (cause["cause"] == "circuit_degradation") is rose
    assert any("packet loss rose from 0% to at least 20%" in line for line in cause["evidence"]) is rose
