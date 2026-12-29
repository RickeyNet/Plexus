"""The vendor-neutral WAN record of a site, read from a stored Meraki snapshot."""

from __future__ import annotations

import pytest
import routes.database as db
from netcontrol import flow_asn, wan_facts
from netcontrol.integrations.meraki.normalize import build_snapshot
from netcontrol.integrations.meraki.wan_facts import read_site_wan_facts, site_wan_facts

SITE = "N_1"


def _raw(*, address="1 Example Way", position=(10.5, 20.5), uplinks=None):
    device = {"serial": "Q2XX-0001", "name": "edge", "model": "MX68", "networkId": SITE, "productType": "appliance"}
    if address:
        device["address"] = address
    if position:
        device["lat"], device["lng"] = position
    if uplinks is None:
        uplinks = [
            {"interface": "wan1", "status": "active", "publicIp": "198.51.100.10"},
            {"interface": "wan2", "status": "failed", "publicIp": "203.0.113.10"},
        ]
    return {
        "organization": {"id": "1", "name": "Example"},
        "networks": [{"id": SITE, "name": "Branch"}],
        "devices": [device],
        "org": {
            "uplink_statuses": [{"serial": "Q2XX-0001", "networkId": SITE, "uplinks": uplinks}],
            "vpn_statuses": [
                {
                    "networkId": SITE,
                    "deviceSerial": "Q2XX-0001",
                    "thirdPartyVpnPeers": [{"name": "partner", "reachability": "unreachable"}],
                }
            ],
            "uplink_loss_latency": [
                {
                    "t0": "2026-01-01T00:00:00Z",
                    "t1": "2026-01-01T00:05:00Z",
                    "rows": [
                        {
                            "serial": "Q2XX-0001",
                            "uplink": "wan1",
                            "timeSeries": [{"lossPercent": 0.0, "latencyMs": 12.0}],
                        }
                    ],
                }
            ],
        },
    }


@pytest.fixture
def no_records(monkeypatch):
    async def none(*_args, **_kwargs):
        return []

    monkeypatch.setattr(db, "list_circuits", none)
    monkeypatch.setattr(db, "get_hosts_by_ids", none)


@pytest.fixture
def asn(monkeypatch):
    async def lookup(ips):
        return {ip: {"asn": 64500, "asn_organization": "Example Carrier"} for ip in ips}

    monkeypatch.setattr(wan_facts, "lookup_flow_asns", lookup)


async def test_two_wan_site(no_records, asn):
    site = await read_site_wan_facts(1, build_snapshot(_raw()), SITE)
    assert (site.address, site.lat, site.lng) == ("1 Example Way", 10.5, 20.5)
    one, two = site.uplinks
    assert (one.name, one.state, one.public_ip, one.asn) == ("wan1", "up", "198.51.100.10", 64500)
    assert (one.isp, one.isp_source) == ("Example Carrier", "asn")
    assert (one.loss_pct, one.latency_ms) == (0.0, 12.0)
    assert (two.name, two.state, two.loss_pct, two.latency_ms) == ("wan2", "down", None, None)
    assert [(t.peer, t.state, t.third_party) for t in site.tunnels] == [("partner", "down", True)]


async def test_cellular_uplink(no_records, asn):
    uplinks = [{"interface": "cellular", "status": "ready", "provider": "Example Mobile"}]
    site = await read_site_wan_facts(1, build_snapshot(_raw(uplinks=uplinks)), SITE)
    (cell,) = site.uplinks
    assert (cell.name, cell.state, cell.public_ip, cell.asn) == ("cellular", "up", None, None)
    assert (cell.isp, cell.isp_source) == ("Example Mobile", "vendor")


async def test_site_without_an_address(no_records, asn):
    site = await read_site_wan_facts(1, build_snapshot(_raw(address="", position=(0, 0))), SITE)
    assert (site.address, site.lat, site.lng) == (None, None, None)


async def test_missing_asn_database(no_records, monkeypatch, tmp_path):
    monkeypatch.setattr(flow_asn, "_database", flow_asn.AsnDatabase(tmp_path / "missing.mmdb"))
    site = await read_site_wan_facts(1, build_snapshot(_raw()), SITE)
    assert [(u.asn, u.isp, u.isp_source) for u in site.uplinks] == [(None, None, None)] * 2


def test_tunnels_are_kept_when_no_uplink_status_was_read():
    raw = _raw()
    del raw["org"]["uplink_statuses"]
    site = site_wan_facts(build_snapshot(raw), SITE)
    assert site.uplinks == []
    assert [(t.device, t.peer, t.state, t.third_party) for t in site.tunnels] == [
        ("Q2XX-0001", "partner", "down", True)
    ]


def test_snapshot_stored_before_sites_carried_a_location():
    snapshot = build_snapshot(_raw())
    for stored in snapshot["sites"]:
        for key in ("address", "lat", "lng"):
            stored.pop(key, None)
    site = site_wan_facts(snapshot, SITE)
    assert (site.address, site.lat, site.lng) == ("1 Example Way", None, None)
    assert [u.state for u in site.uplinks] == ["up", "down"]


async def test_circuit_record_names_the_isp_of_its_uplink(monkeypatch, asn):
    async def circuits(**_kwargs):
        return [{"provider_name": "Example Fibre", "terminations": [{"host_id": 7, "interface_name": "WAN 2"}]}]

    async def hosts(_ids):
        return [{"id": 7, "source_provider": "meraki", "source_org_ref": 1, "source_device_id": "d:Q2XX-0001"}]

    monkeypatch.setattr(db, "list_circuits", circuits)
    monkeypatch.setattr(db, "get_hosts_by_ids", hosts)
    site = await read_site_wan_facts(1, build_snapshot(_raw()), SITE)
    assert [(u.isp, u.isp_source) for u in site.uplinks] == [
        ("Example Carrier", "asn"),
        ("Example Fibre", "circuit"),
    ]


@pytest.mark.parametrize(
    ("status", "online"), [("online", True), ("alerting", True), ("offline", False), ("dormant", False), (None, None)]
)
def test_whether_the_appliance_still_reports(status, online):
    raw = _raw()
    if status:
        raw["org"]["device_statuses"] = [{"serial": "Q2XX-0001", "networkId": SITE, "status": status}]
    assert site_wan_facts(build_snapshot(raw), SITE).edge_online is online


def test_unknown_site():
    assert site_wan_facts(build_snapshot(_raw()), "N_404") is None


async def test_device_nobody_placed_on_the_map_gives_no_position(no_records, asn):
    unplaced = (37.4180951010362, -122.098531723022)
    site = await read_site_wan_facts(1, build_snapshot(_raw(position=unplaced)), SITE)
    assert (site.address, site.lat, site.lng) == ("1 Example Way", None, None)
