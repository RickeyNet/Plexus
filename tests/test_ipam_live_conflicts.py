"""Two devices answering on one IP address (``GET /api/ipam/live-conflicts``):
each rule of ``netcontrol/ipam_live_conflicts.py``, then the route with its
window, VRFs, object scope and MAC Tracking right.

Every name, address and MAC below is invented test data.
"""

from __future__ import annotations

import asyncio
import ipaddress
import time
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db_module
from netcontrol.ipam_live_conflicts import MAX_ADDRESSES_PER_MAC, find_live_conflicts, is_shared_mac
from netcontrol.routes import state

from mcp_helpers import CsrfClient, admin_client, user_client

NOW = datetime.now(UTC)
NET = "192.0.2.0/24"
A, B, C, D = 1, 2, 3, 4


def _stamp(minutes_ago: float = 0) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")


def _mac(n: int) -> str:
    return f"00:00:5e:00:53:{n:02x}"


def _arp(host_id: int, ip: str, mac: str | int, ago: float = 0, interface: str = "Vlan10", vrf: str = "") -> dict:
    return {
        "host_id": host_id,
        "ip_address": ip,
        "mac_address": _mac(mac) if isinstance(mac, int) else mac,
        "interface_name": interface,
        "vrf": vrf,
        "last_seen": _stamp(ago),
    }


def _iface(
    host_id: int, address: str, interface: str = "Vlan10", vrf: str = "", role: str = "primary", site: int | None = None
) -> dict:
    iface = ipaddress.ip_interface(address)
    return {
        "host_id": host_id,
        "hostname": f"router-{host_id:02d}",
        "site_id": site,
        "interface": interface,
        "address": str(iface.ip),
        "network": str(iface.network),
        "vrf_name": vrf,
        "role": role,
    }


# Two routers of one LAN; both hold the server .20 with the same MAC.
LAN = [_iface(A, "192.0.2.2/24"), _iface(B, "192.0.2.3/24")]
AGREED = [_arp(A, "192.0.2.20", 0x20), _arp(B, "192.0.2.20", 0x20)]
CONFLICT = [_arp(A, "192.0.2.50", 0x51), _arp(B, "192.0.2.50", 0x52)]


def _found(arp: list[dict], interfaces: list[dict] = LAN, **kwargs) -> dict[tuple[str, str], dict[str, list[int]]]:
    """(VRF, address) -> MAC -> the devices that hold it."""
    return {
        (c["vrf_name"], c["address"]): {h["mac_address"]: [s["host_id"] for s in h["seen_by"]] for h in c["holders"]}
        for c in find_live_conflicts(arp, interfaces, **kwargs)
    }


def test_two_macs_on_two_devices_of_one_subnet_are_a_conflict():
    [conflict] = find_live_conflicts(AGREED + CONFLICT, LAN)
    assert conflict == {
        "address": "192.0.2.50",
        "vrf_name": "",
        "subnet": NET,
        "holders": [
            {
                "mac_address": _mac(0x50 + n),
                "seen_by": [
                    {"host_id": n, "hostname": f"router-0{n}", "interface": "Vlan10", "last_seen": _stamp()},
                ],
            }
            for n in (A, B)
        ],
    }


def test_one_mac_written_two_ways_is_no_conflict():
    assert not _found([*AGREED, _arp(A, "192.0.2.50", "00:00:5E:00:53:51"), _arp(B, "192.0.2.50", "0000.5e00.5351")])


def test_ipv6_addresses_are_compared_in_any_spelling_and_link_local_ones_never():
    lan = [_iface(A, "2001:db8:0:10::2/64"), _iface(B, "2001:db8:0:10::3/64")]
    found = _found(
        [
            _arp(A, "2001:db8:0:10::50", 0x51),
            _arp(B, "2001:DB8:0:10:0:0:0:50", 0x52),
            _arp(A, "fe80::1", 0x53),
            _arp(B, "fe80::1", 0x54),
        ],
        lan,
    )
    assert list(found) == [("", "2001:db8:0:10::50")]


# ── Seen recently ────────────────────────────────────────────────────────────


def test_a_replaced_network_card_is_no_conflict():
    # router-01 was read again without the entry: the old card is gone.
    old = [_arp(A, "192.0.2.50", 0x51, ago=30), _arp(B, "192.0.2.50", 0x52)]
    assert not _found(AGREED + old)


def test_devices_read_at_different_times_still_conflict():
    earlier = [_arp(A, "192.0.2.20", 0x20, ago=25), _arp(A, "192.0.2.50", 0x51, ago=25)]
    now = [_arp(B, "192.0.2.20", 0x20), _arp(B, "192.0.2.50", 0x52)]
    assert list(_found(earlier + now)) == [("", "192.0.2.50")]


def test_the_ipv6_reading_of_a_device_is_judged_on_its_own():
    lan = [*LAN, _iface(A, "2001:db8:0:10::2/64"), _iface(B, "2001:db8:0:10::3/64")]
    v6 = [_arp(A, "2001:db8:0:10::50", 0x51, ago=20), _arp(B, "2001:db8:0:10::50", 0x52)]
    assert list(_found(AGREED + v6, lan)) == [("", "2001:db8:0:10::50")]


# ── Same VRF, same subnet ────────────────────────────────────────────────────


def test_the_vrf_is_that_of_the_interface_when_the_entry_has_none():
    lan = [_iface(A, "192.0.2.2/24", vrf="blue"), _iface(B, "192.0.2.3/24", vrf="blue")]
    # As SNMP names it: the short interface name, no VRF.
    entries = [_arp(A, "192.0.2.50", 0x51, interface="Vl10"), _arp(B, "192.0.2.50", 0x52, interface="Vl10")]
    assert list(_found(entries, lan)) == [("blue", "192.0.2.50")]
    lan[1]["vrf_name"] = "red"
    assert not _found(entries, lan)


def test_an_entry_with_a_vrf_is_in_that_vrf():
    lan = [_iface(host, f"192.0.2.{host + 1}/24", vrf=vrf) for host in (A, B) for vrf in ("blue", "red")]
    entries = [_arp(A, "192.0.2.50", 0x51, interface="", vrf="blue"), _arp(B, "192.0.2.50", 0x52, interface="")]
    assert not _found(entries, lan)
    entries[1]["vrf"] = "red"
    assert not _found(entries, lan)
    entries[1]["vrf"] = "blue"
    assert list(_found(entries, lan)) == [("blue", "192.0.2.50")]


@pytest.mark.parametrize(
    "interfaces",
    [
        [_iface(A, "192.0.2.2/24")],
        [_iface(A, "192.0.2.2/24"), _iface(B, "198.51.100.3/24")],
        [_iface(A, "192.0.2.2/24"), _iface(B, "192.0.2.3/32")],
        [_iface(A, "192.0.2.2/24"), _iface(B, "192.0.2.3/24", role="virtual")],
    ],
    ids=["no interfaces", "other subnet", "loopback", "virtual address only"],
)
def test_both_devices_need_an_interface_in_the_subnet(interfaces):
    assert not _found(CONFLICT, interfaces)


# ── Separate sites ───────────────────────────────────────────────────────────


def test_a_range_reused_at_sites_with_the_same_gateway_address_is_no_conflict():
    branches = [_iface(A, "192.0.2.1/24"), _iface(B, "192.0.2.1/24")]
    assert not _found([*CONFLICT, _arp(A, "192.0.2.1", 0x01), _arp(B, "192.0.2.1", 0x02)], branches)
    assert not _found(CONFLICT, branches)


def test_a_range_reused_at_different_inventory_sites_is_no_conflict():
    def at(one: int | None, other: int | None) -> list[dict]:
        return [_iface(A, "192.0.2.2/24", site=one), _iface(B, "192.0.2.3/24", site=other)]

    assert not _found(CONFLICT, at(7, 8))
    assert _found(CONFLICT, at(7, 7)) and _found(CONFLICT, at(7, None)) and _found(CONFLICT, at(None, None))
    # A subnet stretched over two sites: both hold the same server.
    assert list(_found(AGREED + CONFLICT, at(7, 8))) == [("", "192.0.2.50")]


def test_devices_that_agree_on_nothing_and_differ_on_much_are_on_separate_networks():
    """Router pairs at two branches: .2 and .3 at each, so a .2 and a .3 with
    other addresses, no site recorded, and the same HSRP MAC on .1."""
    pairs = [_iface(host, f"192.0.2.{2 + host % 2}/24") for host in (A, B, C, D)]
    vip = [_arp(host, "192.0.2.1", "00:00:0c:07:ac:0a") for host in (A, B, C, D)]
    here = [_arp(host, f"192.0.2.{n}", n) for host in (A, B) for n in (50, 51, 52)]
    there = [_arp(host, f"192.0.2.{n}", 0x80 + n) for host in (C, D) for n in (50, 51, 52)]
    assert not _found(vip + here + there, pairs)
    # One router of each pair, whose own addresses differ.
    assert not _found([r for r in vip + here + there if r["host_id"] in (A, D)], pairs)
    # A conflict inside one branch is that branch's only.
    here[3]["mac_address"] = _mac(0x99)
    assert _found(vip + here + there, pairs) == {("", "192.0.2.50"): {_mac(50): [A], _mac(0x99): [B]}}


def test_a_point_to_point_range_reused_on_two_links_is_no_conflict():
    """One end of each link is in the inventory, no site recorded, and only
    router-01 lists its own address in its ARP table."""
    links = [_iface(A, "192.0.2.1/30"), _iface(B, "192.0.2.2/30")]
    near = [_arp(A, "192.0.2.1", 0x01), _arp(A, "192.0.2.2", 0x0A)]
    far = [_arp(B, "192.0.2.1", 0x0B)]
    assert not _found(near + far, links)
    # Both list their own address: they differ on two addresses.
    assert not _found([*near, *far, _arp(B, "192.0.2.2", 0x02)], links)
    # The same on a LAN, and with the entry held by a neighbour of the owner.
    lan = [*LAN, _iface(C, "192.0.2.4/24")]
    assert not _found([_arp(A, "192.0.2.2", 0x02), _arp(B, "192.0.2.2", 0x0B)])
    held = [_arp(A, "192.0.2.20", 0x20), _arp(C, "192.0.2.20", 0x20), _arp(C, "192.0.2.2", 0x02)]
    assert not _found([*held, _arp(B, "192.0.2.2", 0x0B)], lan)
    # Routers that agree on an address are on one network: a conflict.
    assert list(_found([*AGREED, _arp(A, "192.0.2.2", 0x02), _arp(B, "192.0.2.2", 0x0B)])) == [("", "192.0.2.2")]


def test_macs_repeated_at_every_site_prove_no_shared_network():
    branches = [_iface(A, "192.0.2.1/24"), _iface(B, "192.0.2.1/24")]
    repeated = [_arp(h, "192.0.2.9", "02:42:c0:00:02:09") for h in (A, B)]  # a container's
    anycast = [_arp(h, "192.0.2.1", 0x01) for h in (A, B)]  # the gateway of both
    assert not _found(CONFLICT + repeated + anycast, branches)


def test_devices_agree_through_a_third_one():
    lan = [_iface(A, "192.0.2.2/24", site=7), _iface(B, "192.0.2.3/24", site=8), _iface(C, "192.0.2.4/24")]
    chain = [_arp(A, "192.0.2.20", 0x20), _arp(C, "192.0.2.20", 0x20)]
    chain += [_arp(C, "192.0.2.21", 0x21), _arp(B, "192.0.2.21", 0x21)]
    assert list(_found(CONFLICT + chain, lan)) == [("", "192.0.2.50")]
    assert not _found(CONFLICT + chain[:3], lan)


# ── Virtual routers, clusters and proxy ARP ──────────────────────────────────


@pytest.mark.parametrize(
    "mac",
    [
        "00:00:0c:07:ac:0a",
        "00:00:0c:9f:f0:0a",
        "00:05:73:a0:00:0a",
        "00:00:5e:00:01:0a",
        "00:00:5e:00:02:0a",
        "00:07:b4:00:0a:01",
        "03:bf:c0:00:02:32",
        "ff:ff:ff:ff:ff:ff",
        "00:00:00:00:00:00",
        "incomplete",
        "",
    ],
)
def test_virtual_multicast_and_missing_macs_are_no_conflict(mac):
    entries = [*AGREED, _arp(A, "192.0.2.1", mac), _arp(B, "192.0.2.1", 0x03)]
    assert not _found(entries)


def test_two_glbp_forwarders_are_no_conflict_and_a_plain_mac_is_no_virtual_one():
    glbp = [_arp(A, "192.0.2.1", "00:07:b4:00:0a:01"), _arp(B, "192.0.2.1", "00:07:b4:00:0a:02")]
    assert not _found(AGREED + glbp)
    assert not is_shared_mac("00:00:5e:00:53:01") and not is_shared_mac("00:00:0c:9f:00:01")


def test_a_router_answering_for_another_address_is_proxy_arp():
    lan = [*LAN, _iface(C, "192.0.2.4/24")]
    router = _arp(A, "192.0.2.4", 0x04)
    proxied = [_arp(A, "192.0.2.50", 0x04), _arp(B, "192.0.2.50", 0x52)]
    assert not _found([*AGREED, router, *proxied], lan)
    assert _found([*AGREED, *proxied], lan), "nothing tells that this MAC is a router's"


def test_a_device_on_a_routers_own_address_is_a_conflict():
    lan = [*LAN, _iface(C, "192.0.2.4/24")]
    entries = [*AGREED, _arp(A, "192.0.2.4", 0x04), _arp(B, "192.0.2.4", 0x99)]
    assert list(_found(entries, lan)) == [("", "192.0.2.4")]


def test_routers_answering_on_their_virtual_address_with_their_own_mac_are_no_conflict():
    lan = [*LAN, *(_iface(h, "192.0.2.1/24", role="virtual") for h in (A, B))]
    own = [_arp(A, "192.0.2.2", 0x02), _arp(B, "192.0.2.3", 0x03)]
    vip = [_arp(A, "192.0.2.1", 0x02), _arp(B, "192.0.2.1", 0x03)]
    assert not _found(AGREED + own + vip, lan)


def test_a_mac_answering_for_many_addresses_is_proxy_arp():
    def held(count: int) -> list[dict]:
        others = [_arp(A, f"192.0.2.{100 + n}", 0x51) for n in range(count - 1)]
        return AGREED + CONFLICT + others

    assert _found(held(MAX_ADDRESSES_PER_MAC))
    assert not _found(held(MAX_ADDRESSES_PER_MAC + 1))


# ── Scope and size ───────────────────────────────────────────────────────────


def test_scope_lists_what_the_devices_saw_and_judges_by_every_row():
    lan = [*LAN, _iface(C, "192.0.2.4/24")]
    entries = [*AGREED, *CONFLICT, _arp(C, "192.0.2.20", 0x20), _arp(C, "192.0.2.50", 0x51)]
    assert _found(entries, lan, host_ids={A, B}) == {("", "192.0.2.50"): {_mac(0x51): [A], _mac(0x52): [B]}}
    assert not _found(entries, lan, host_ids={A, C}), "both hold the same MAC"
    assert not _found(entries, lan, host_ids=frozenset())
    # Only router C (out of scope) tells that .51 is a router's MAC.
    proxied = [*AGREED, _arp(C, "192.0.2.4", 0x51), *CONFLICT]
    assert not _found(proxied, lan, host_ids={A, B})


def test_a_range_reused_at_hundreds_of_sites_stays_fast():
    """100,000 entries, every address held by 400 devices: comparing devices
    pair by pair would take minutes."""
    interfaces = [_iface(host, "192.0.2.1/24") for host in range(1, 401)]
    entries = [
        _arp(host, f"192.0.2.{n}", f"00:16:3e:{host >> 8:02x}:{host & 255:02x}:{n:02x}")
        for host in range(1, 401)
        for n in range(2, 252)
    ]
    started = time.perf_counter()
    assert not _found(entries, interfaces)
    assert time.perf_counter() - started < 10


# ── The route ────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _fresh_limits(monkeypatch):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


async def _store(rows: list[dict]) -> None:
    db = await db_module.get_db()
    try:
        await db.executemany(
            """INSERT INTO arp_table (host_id, ip_address, mac_address, interface_name, vrf, last_seen)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(host_id, ip_address, vrf) DO UPDATE SET last_seen = excluded.last_seen""",
            [tuple(row.values()) for row in rows],
        )
        await db.commit()
    finally:
        await db.close()


@pytest.fixture
def network(admin) -> dict[str, int]:
    """core-r1 (group core) and edge-r1, edge-r2 (group edge) on one LAN in
    VRF blue; core-r1 and edge-r2 hold .50 with one MAC, edge-r1 with another."""
    ids: dict[str, int] = {}
    for name in ("core", "edge"):
        resp = admin.post("/api/inventory", json={"name": name})
        assert resp.status_code == 201, resp.text
        ids[name] = int(resp.json()["id"])
    for n, (group, name) in enumerate((("core", "core-r1"), ("edge", "edge-r1"), ("edge", "edge-r2")), 2):
        body = {"hostname": name, "ip_address": f"198.51.100.{n}"}
        resp = admin.post(f"/api/inventory/{ids[group]}/hosts", json=body)
        assert resp.status_code == 201, resp.text
        ids[name] = int(resp.json()["id"])
        row = _iface(ids[name], f"192.0.2.{n}/24", vrf="blue")
        row |= {"interface_key": "vlan10", "prefix_length": 24, "protocol": "", "svi_vid": 10}
        assert asyncio.run(db_module.replace_host_bindings(ids[name], [row], {}))
    asyncio.run(
        _store(
            [_arp(ids[r], "192.0.2.20", 0x20) for r in ("core-r1", "edge-r1", "edge-r2")]
            + [_arp(ids[r], "192.0.2.50", m) for r, m in (("core-r1", 0x51), ("edge-r1", 0x52), ("edge-r2", 0x51))]
        )
    )
    return ids


def _get(client: CsrfClient) -> dict:
    resp = client.get("/api/ipam/live-conflicts")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_the_route_lists_each_mac_with_its_devices(admin, network):
    body = _get(admin)
    assert body["total"] == 1 and body["mac_visible"] is True
    [conflict] = body["conflicts"]
    assert (conflict["address"], conflict["vrf_name"], conflict["subnet"]) == ("192.0.2.50", "blue", NET)
    assert [(h["mac_address"], [s["hostname"] for s in h["seen_by"]]) for h in conflict["holders"]] == [
        (_mac(0x51), ["core-r1", "edge-r2"]),
        (_mac(0x52), ["edge-r1"]),
    ]
    first = conflict["holders"][0]["seen_by"][0]
    assert first == {
        "host_id": network["core-r1"],
        "hostname": "core-r1",
        "interface": "Vlan10",
        "last_seen": _stamp(),
    }


def test_the_window_follows_the_collection_schedule(admin, network, monkeypatch):
    asyncio.run(
        _store([_arp(network["edge-r1"], ip, mac, ago=180) for ip, mac in (("192.0.2.20", 0x20), ("192.0.2.50", 0x52))])
    )
    monkeypatch.setattr(state, "TOPOLOGY_DISCOVERY_CONFIG", {"enabled": False})
    # Read by hand: a day. Every 30 minutes: two hours, so edge-r1 (last read
    # three hours ago) says nothing about now.
    monkeypatch.setattr(state, "MAC_TRACKING_CONFIG", {"enabled": False, "interval_seconds": 1800})
    body = _get(admin)
    assert (body["total"], body["window_minutes"]) == (1, 1440)
    monkeypatch.setattr(state, "MAC_TRACKING_CONFIG", {"enabled": True, "interval_seconds": 1800})
    body = _get(admin)
    assert (body["total"], body["window_minutes"]) == (0, 120)


def test_macs_need_mac_tracking_and_the_route_needs_ipam(admin, network):
    ipam_only = user_client(admin, "conflict-ipam", features=["ipam"])
    body = _get(ipam_only)
    assert body["total"] == 1 and body["mac_visible"] is False
    assert [h["mac_address"] for h in body["conflicts"][0]["holders"]] == ["", ""]
    assert "00:00:5e" not in str(body)
    both = _get(user_client(admin, "conflict-both", features=["ipam", "mac-tracking"]))
    assert both["mac_visible"] is True and both["conflicts"][0]["holders"][0]["mac_address"] == _mac(0x51)
    neither = user_client(admin, "conflict-none", features=["mac-tracking"])
    assert neither.get("/api/ipam/live-conflicts").status_code == 403


def test_object_scope_hides_what_other_groups_devices_saw(admin, network):
    features = ["ipam", "mac-tracking"]
    core = user_client(admin, "conflict-core", features=features, read_groups=[network["core"]])
    body = _get(core)
    assert (body["conflicts"], body["total"]) == ([], 0)
    edge = _get(user_client(admin, "conflict-edge", features=features, read_groups=[network["edge"]]))
    assert edge["total"] == 1 and "core-r1" not in str(edge)
    seen = [s["hostname"] for h in edge["conflicts"][0]["holders"] for s in h["seen_by"]]
    assert sorted(seen) == ["edge-r1", "edge-r2"]
