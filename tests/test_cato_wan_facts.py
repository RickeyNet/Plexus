"""A Cato site's WAN facts from a stored snapshot, and the outage cause its
alerts carry from them."""

from __future__ import annotations

import netcontrol.routes.topology_availability as tracking
import pytest
from netcontrol.integrations.cato.normalize import build_snapshot
from netcontrol.integrations.cato.sample import _iface, _site, _socket
from netcontrol.integrations.cato.wan_facts import sites_wan_facts
from routes.db import monitoring as db_monitoring

FIBRE = "Example Fibre"


def _at(minutes: int) -> str:
    return f"2026-01-01 12:{minutes:02d}:00"


def _snapshot(minutes: int = 0, *, second_up: bool = True, provider: str = "Example Cable") -> dict:
    """An account with one Socket site of two WAN links."""

    def wan(ident: str, ip: str, isp: str, up: bool) -> dict:
        return _iface(ident, f"WAN 0{ident}", pop="Example PoP" if up else "", ip=ip, provider=isp,
                      role=f"wan_{ident}", up=100, down=100)

    socket = _socket(
        "71", "delta-socket", "S-71", "X1500", connected=True, pop="Example PoP",
        wans=[wan("1", "203.0.113.10", FIBRE, True), wan("2", "198.51.100.20", provider, second_up)],
    )
    snapshot = build_snapshot(
        {
            "account": {"id": "1", "name": "Example"},
            "timestamp": "",
            "sites": [_site("71", "delta-site", pop="Example PoP", city="Example City", devices=[socket])],
            "errors": [],
            "options": {"include_users": False},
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


def test_links_isp_and_tunnel_are_read_and_the_rest_stays_unknown():
    site = sites_wan_facts(_snapshot(second_up=False, provider=""), ["71"])["71"]
    first, second = site.uplinks
    assert (first.name, first.state, first.public_ip, first.isp) == ("WAN 01", "up", "203.0.113.10", FIBRE)
    assert (second.name, second.state, second.isp, second.isp_source) == ("WAN 02", "down", None, None)
    # The sample account has no measurement, address, coordinates or power signal.
    assert (first.loss_pct, first.latency_ms, first.measured_at, first.samples) == (None, None, None, [])
    assert (site.address, site.lat, site.lng, site.power, site.other_sites_down) == (None, None, None, [], None)
    assert site.edge_online is True
    assert [t.state for t in site.tunnels] == ["up"]


def test_measured_loss_and_latency_are_read():
    snapshot = _snapshot()
    edge = next(e for e in snapshot["edges"] if e["kind"] == "uplink")
    edge["metric_samples"] = [
        {"start": _at(0), "at": _at(5), "loss_pct": 0.0, "latency_ms": 20.0},
        {"start": _at(5), "at": _at(10), "loss_pct": None, "latency_ms": None, "in_bps": 1.0, "out_bps": 1.0},
    ]
    link = sites_wan_facts(snapshot, ["71"])["71"].uplinks[0]
    assert (link.loss_pct, link.latency_ms, link.measured_at) == (0.0, 20.0, _at(5))
    assert len(link.samples) == 2


async def test_a_site_with_one_link_down_names_the_isp_link(notices):
    await tracking.record_snapshot_states("cato", 43, _snapshot(0), now=_at(0))
    await tracking.record_snapshot_states("cato", 43, _snapshot(5, second_up=False), now=_at(5))
    (notice,) = [n for n in notices if (n.get("outage_cause") or {})]
    cause = notice["outage_cause"]
    assert cause["cause"] == "isp_link_down"
    assert "WAN 02 (Example Cable) is down." in cause["evidence"]


async def test_a_status_read_finds_degradation_in_the_stored_history(notices):
    before = _snapshot()
    edge = next(e for e in before["edges"] if e["kind"] == "uplink" and e["b_port"] == "WAN 02")
    edge["metric_samples"] = [
        {"start": at, "at": at, "loss_pct": loss, "latency_ms": 20.0}
        for at, loss in (("2026-01-01 11:00:00", 0.0), (_at(0), 30.0), (_at(5), 30.0))
    ]
    await tracking.record_snapshot_states("cato", 42, before, now=_at(5))
    await tracking.record_snapshot_states(
        "cato", 42, _snapshot(10, second_up=False), now=_at(10), status_read=True, base_snapshot=before
    )
    (cause,) = [n["outage_cause"] for n in notices if n.get("outage_cause")]
    assert cause["cause"] == "circuit_degradation"
    assert any("packet loss rose from 0% to at least 30%" in line for line in cause["evidence"])
