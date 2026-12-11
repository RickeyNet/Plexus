"""IPAM's live addresses: the addresses ARP and NDP tables and DHCP leases
saw in the last SEEN_WINDOW_DAYS days, counted in the subnet list, the
subnet drill-down, the address lookup and the utilization snapshots.

Every name, address and MAC below is invented test data.
"""

from __future__ import annotations

import asyncio
import ipaddress

import pytest
import routes.database as db_module
from netcontrol.routes import state
from routes.db.ipam import SEEN_WINDOW_DAYS, _address_pattern, _SeenIndex

from mcp_helpers import CsrfClient, admin_client, user_client
from query_counter import statements_counted

SUBNET = "192.0.2.0/24"
V6_SUBNET = "2001:db8:0:10::/64"
STALE = "2000-01-01 00:00:00"


def _mac(last_octet: str) -> str:
    return f"00:00:5e:00:53:{last_octet}"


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


def _bindings(host_id: int, *addresses: tuple[str, str, str]) -> None:
    """Give a host the interface addresses (interface, address/len, VRF) its
    stored configuration would."""
    rows = []
    for interface, address, vrf in addresses:
        iface = ipaddress.ip_interface(address)
        rows.append(
            {
                "interface": interface,
                "interface_key": interface.lower(),
                "address": str(iface.ip),
                "prefix_length": iface.network.prefixlen,
                "network": str(iface.network),
                "vrf_name": vrf,
                "role": "primary",
                "protocol": f"ipv{iface.version}",
                "svi_vid": 10,
            }
        )
    assert asyncio.run(db_module.replace_host_bindings(host_id, rows, {}))


async def _sightings(arp: list[tuple], leases: list[tuple]) -> None:
    """ARP rows (host_id, ip, mac, vrf, stale) and DHCP leases (ip, mac,
    hostname, state, stale) of one invented DHCP server."""
    db = await db_module.get_db()
    try:
        for host_id, ip, mac, vrf, stale in arp:
            if stale:
                await db.execute(
                    "INSERT INTO arp_table (host_id, ip_address, mac_address, vrf, last_seen) VALUES (?, ?, ?, ?, ?)",
                    (host_id, ip, mac, vrf, STALE),
                )
            else:
                await db.execute(
                    "INSERT INTO arp_table (host_id, ip_address, mac_address, vrf) VALUES (?, ?, ?, ?)",
                    (host_id, ip, mac, vrf),
                )
        if leases:
            cursor = await db.execute(
                "INSERT INTO dhcp_servers (provider, name) VALUES ('opnsense', 'dhcp-lab') RETURNING id"
            )
            server_id = int((await cursor.fetchone())[0])
            for ip, mac, hostname, lease_state, stale in leases:
                await db.execute(
                    """INSERT INTO dhcp_leases (server_id, address, mac_address, hostname, state, discovered_at)
                       VALUES (?, ?, ?, ?, ?, """
                    + ("?)" if stale else "datetime('now'))"),
                    (server_id, ip, mac, hostname, lease_state, *((STALE,) if stale else ())),
                )
        await db.commit()
    finally:
        await db.close()


@pytest.fixture
def live(admin) -> dict[str, int]:
    """Core: a switch that is the gateway of 192.0.2.0/24 and of an IPv6 /64
    (management address elsewhere) and a printer in the subnet. Edge: a
    switch that is the gateway of the same range in VRF blue. A local prefix
    with an allocation and a reserved range; ARP rows (fresh, stale, other
    VRF, IPv6, link-local), DHCP leases (active, expired, stale), and the
    access port one MAC was learned on."""
    groups = {"core": _group(admin, "live-core"), "edge": _group(admin, "live-edge")}
    core_sw = _host(admin, groups["core"], "core-sw-01", "198.51.100.1")
    _host(admin, groups["core"], "printer-01", "192.0.2.20")
    edge_sw = _host(admin, groups["edge"], "edge-sw-01", "203.0.113.1")
    _bindings(core_sw, ("Vlan10", "192.0.2.1/24", ""), ("Vlan10", "2001:db8:0:10::1/64", ""))
    _bindings(edge_sw, ("Vlan30", "192.0.2.1/24", "blue"))
    assert admin.post("/api/ipam/prefixes", json={"subnet": SUBNET}).status_code == 201
    resp = admin.post(f"/api/ipam/subnets/{SUBNET}/allocations", json={"address": "192.0.2.30", "hostname": "nas-01"})
    assert resp.status_code == 201, resp.text
    resp = admin.post(
        f"/api/ipam/subnets/{SUBNET}/reservations",
        json={"start_ip": "192.0.2.200", "end_ip": "192.0.2.209", "reason": "lab"},
    )
    assert resp.status_code == 200, resp.text
    asyncio.run(
        _sightings(
            arp=[
                (core_sw, "192.0.2.1", _mac("01"), "", False),  # the switch's own interface
                (core_sw, "192.0.2.20", _mac("20"), "", False),  # the printer (inventory)
                (core_sw, "192.0.2.30", _mac("30"), "", False),  # the allocation
                (core_sw, "192.0.2.4", _mac("04"), "", False),  # nothing records it
                (core_sw, "192.0.2.205", _mac("c5"), "", False),  # in the reserved range
                (core_sw, "192.0.2.41", _mac("29"), "", True),  # too long ago
                (core_sw, "2001:db8:0:10::40", _mac("40"), "", False),  # NDP (an OPNsense collection)
                (core_sw, "fe80::1", _mac("fe"), "", False),  # link-local: no subnet holds it
                (edge_sw, "192.0.2.50", _mac("50"), "blue", False),  # VRF blue
                (edge_sw, "192.0.2.70", _mac("70"), "", False),  # another group's switch
            ],
            leases=[
                ("192.0.2.4", _mac("04"), "laptop-04", "active", False),
                ("192.0.2.60", _mac("60"), "phone-60", "Active", False),
                ("192.0.2.61", _mac("61"), "old-61", "expired", False),
                ("192.0.2.62", _mac("62"), "gone-62", "active", True),
            ],
        )
    )
    asyncio.run(db_module.upsert_mac_entry(core_sw, _mac("04"), 10, "Gi1/0/4"))
    asyncio.run(db_module.record_mac_history(_mac("04"), core_sw, "Gi1/0/4", 10))
    # An uplink sighting is no location (MAC tracking keeps no history of it).
    asyncio.run(db_module.record_mac_history(_mac("04"), edge_sw, "Te1/1/1", 10, is_uplink=True))
    return {**groups, "core_sw": core_sw, "edge_sw": edge_sw}


def _overview(client: CsrfClient) -> tuple[dict, dict[tuple[str, str], dict]]:
    resp = client.get("/api/ipam/overview")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body["summary"], {(s["subnet"], s["vrf_name"] or ""): s for s in body["subnets"]}


def test_the_overview_counts_seen_unrecorded_and_in_use(admin, live):
    summary, subnets = _overview(admin)
    sub = subnets[(SUBNET, "")]
    # The inventory host addresses, as before.
    assert sub["allocated_address_count"] == sub["used_count"] == 1
    # .1 .4 .20 .30 .60 .70 .205: fresh ARP of the global table and active,
    # fresh leases; not the stale .41/.62, the expired .61 or blue's .50.
    assert sub["seen_address_count"] == 7
    # Not .1 (an interface), .20 (a host), .30 (an allocation), .205 (reserved).
    assert sub["unrecorded_address_count"] == 3
    # The union, each address once: the seven seen (which hold .20 and .30).
    assert sub["in_use_address_count"] == 7
    assert sub["reserved_address_count"] == 10
    # 254 usable - 10 reserved - 6 in use outside the reserved range.
    assert sub["available_address_count"] == 238
    assert sub["utilization_pct"] == round(7 / 254 * 100, 1)
    # The same range in VRF blue holds blue's address only.
    blue = subnets[(SUBNET, "blue")]
    assert (blue["seen_address_count"], blue["unrecorded_address_count"], blue["in_use_address_count"]) == (1, 1, 1)
    # NDP: an IPv6 address in the /64; the link-local one in no subnet.
    v6 = subnets[(V6_SUBNET, "")]
    assert (v6["seen_address_count"], v6["unrecorded_address_count"]) == (1, 1)
    assert not any(key[0].startswith("fe80") for key in subnets)
    assert summary["seen_window_days"] == SEEN_WINDOW_DAYS
    assert (summary["seen_address_count"], summary["unrecorded_address_count"]) == (9, 5)


def test_the_overview_reads_each_source_once(admin, live, monkeypatch):
    with statements_counted(monkeypatch) as before:
        _overview(admin)
    asyncio.run(
        _sightings(
            arp=[(live["core_sw"], f"192.0.2.{n}", _mac(f"{n:02x}"), "", False) for n in range(100, 150)],
            leases=[(f"192.0.2.{n}", _mac(f"{n:02x}"), f"pc-{n}", "active", False) for n in range(150, 180)],
        )
    )
    with statements_counted(monkeypatch) as after:
        _, subnets = _overview(admin)
    assert subnets[(SUBNET, "")]["seen_address_count"] == 7 + 80
    # No query per address or per subnet: as many statements either way.
    assert len(after) == len(before)
    assert sum("arp_table" in sql for sql in after) == 1
    assert sum("dhcp_leases" in sql for sql in after) == 1


def test_a_scoped_reader_counts_the_sightings_of_their_devices_only(admin, live):
    reader = user_client(admin, "live-reader", features=["ipam"], read_groups=[live["core"]])
    _, subnets = _overview(reader)
    # The core switch's ARP rows; no DHCP lease (a DHCP server is in no group).
    assert subnets[(SUBNET, "")]["seen_address_count"] == 5
    detail = reader.get(f"/api/ipam/subnets/{SUBNET}").json()
    listed = {row["ip_address"] for row in detail["allocations"]}
    assert "192.0.2.70" not in listed and "192.0.2.60" not in listed
    # VRF blue's range is the edge group's (its switch is the gateway): out of scope.
    blue = reader.get(f"/api/ipam/subnets/{SUBNET}", params={"vrf": "blue"}).json()
    assert blue["allocations"] == [] and blue["summary"]["seen_address_count"] == 0
    edge_reader = user_client(admin, "live-edge-reader", features=["ipam"], read_groups=[live["edge"]])
    blue = edge_reader.get(f"/api/ipam/subnets/{SUBNET}", params={"vrf": "blue"}).json()
    assert [row["ip_address"] for row in blue["allocations"]] == ["192.0.2.50"]


def test_the_drilldown_lists_unrecorded_addresses_with_where_they_were_seen(admin, live):
    resp = admin.get(f"/api/ipam/subnets/{SUBNET}")
    assert resp.status_code == 200, resp.text
    detail = resp.json()
    assert detail["mac_visible"] is True
    rows = {row["ip_address"]: row for row in detail["allocations"]}
    seen_rows = sorted(ip for ip, row in rows.items() if row["source_type"] == "seen")
    # No vrf: the global table, as the subnet list's row without a VRF; not
    # blue's .50, and the leases (they have no VRF).
    assert seen_rows == ["192.0.2.4", "192.0.2.60", "192.0.2.70"]
    laptop = rows["192.0.2.4"]
    assert laptop["hostname"] == "laptop-04" and laptop["seen_via"] == ["arp", "dhcp"]
    assert laptop["mac_address"] == _mac("04") and laptop["last_seen"]
    assert (laptop["location"]["hostname"], laptop["location"]["port_name"], laptop["location"]["vlan"]) == (
        "core-sw-01",
        "Gi1/0/4",
        10,
    )
    assert rows["192.0.2.60"]["seen_via"] == ["dhcp"] and rows["192.0.2.60"]["location"] is None
    # A recorded address says when it was seen; one not seen says nothing.
    printer = rows["192.0.2.20"]
    assert printer["source_type"] == "inventory" and printer["last_seen"] and printer["mac_address"] == _mac("20")
    assert rows["192.0.2.30"]["source_type"] == "local" and rows["192.0.2.30"]["seen_via"] == ["arp"]
    assert "192.0.2.205" not in rows and "192.0.2.41" not in rows
    summary = detail["summary"]
    assert summary["total_addresses"] == 256
    assert (summary["seen_address_count"], summary["unrecorded_address_count"]) == (7, 3)
    assert summary["in_use_address_count"] == 7
    assert summary["available_address_count"] == 254 - 10 - 6
    assert summary["utilization_pct"] == round(7 / 254 * 100, 1)
    # A live address is no free one.
    assert "192.0.2.2" in detail["available_preview"] and "192.0.2.4" not in detail["available_preview"]


async def _collected_lease(provider: str, name: str, ip: str, hostname: str, client_id: str, metadata: str) -> None:
    """A lease of an invented collection-fed DHCP server (a topology
    source's), with the holder its collection named."""
    db = await db_module.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO dhcp_servers (provider, name) VALUES (?, ?) RETURNING id", (provider, name)
        )
        server_id = int((await cursor.fetchone())[0])
        await db.execute(
            """INSERT INTO dhcp_leases (server_id, address, hostname, client_id, state, metadata_json)
               VALUES (?, ?, ?, ?, 'active', ?)""",
            (server_id, ip, hostname, client_id, metadata),
        )
        await db.commit()
    finally:
        await db.close()


def test_the_drilldown_names_the_holder_a_lease_reports(admin, live):
    asyncio.run(
        _collected_lease(
            "cato",
            "Example (Cato)",
            "192.0.2.90",
            "alex-laptop",
            "alex@example.com",
            '{"source": "remote_user", "pool": "Default range"}',
        )
    )
    asyncio.run(_collected_lease("cato", "Other (Cato)", "192.0.2.91", "kiosk-91", "", "not json"))
    detail = admin.get(f"/api/ipam/subnets/{SUBNET}").json()
    rows = {row["ip_address"]: row for row in detail["allocations"]}
    remote = rows["192.0.2.90"]
    assert (remote["source_type"], remote["hostname"], remote["seen_via"]) == ("seen", "alex-laptop", ["dhcp"])
    assert remote["lease"] == {
        "provider": "cato",
        "server_name": "Example (Cato)",
        "source": "remote_user",
        "client_id": "alex@example.com",
    }
    # Unreadable metadata names no kind of holder; a DHCP server's lease none either.
    assert rows["192.0.2.91"]["lease"]["source"] == ""
    assert rows["192.0.2.60"]["lease"] == {
        "provider": "opnsense",
        "server_name": "dhcp-lab",
        "source": "",
        "client_id": "",
    }
    # Seen in an ARP table only, or not at all: no lease.
    assert rows["192.0.2.70"]["lease"] is None and rows["192.0.2.30"]["lease"] is None
    assert admin.get("/api/ipam/address/192.0.2.90").json()["seen"]["lease"]["client_id"] == "alex@example.com"


def test_the_drilldown_of_a_vrf_lists_that_vrfs_addresses_only(admin, live):
    resp = admin.get(f"/api/ipam/subnets/{SUBNET}", params={"vrf": "blue"})
    assert resp.status_code == 200, resp.text
    detail = resp.json()
    # Blue's ARP row only: not the global printer (.20), allocation (.30) or
    # ARP rows, and no DHCP lease (a lease is in the global table).
    rows = {row["ip_address"]: row for row in detail["allocations"]}
    assert list(rows) == ["192.0.2.50"] and rows["192.0.2.50"]["source_type"] == "seen"
    assert rows["192.0.2.50"]["seen_via"] == ["arp"]
    summary = detail["summary"]
    assert (summary["inventory_host_count"], summary["external_allocation_count"]) == (0, 0)
    assert (summary["seen_address_count"], summary["unrecorded_address_count"]) == (1, 1)
    assert summary["in_use_address_count"] == 1
    # Reserved ranges have no VRF: they hold the range in every VRF.
    assert summary["reserved_address_count"] == 10 and len(detail["reservations"]) == 1
    # The free addresses of blue: global hosts and leases take none of them.
    assert "192.0.2.4" in detail["available_preview"] and "192.0.2.20" in detail["available_preview"]
    # The prefix records of the subnet in blue: the global one is not.
    assert detail["prefixes"] == []


_AGREE = (
    "inventory_host_count",
    "external_allocation_count",
    "seen_address_count",
    "unrecorded_address_count",
    "in_use_address_count",
    "reserved_address_count",
    "available_address_count",
    "utilization_pct",
)


def test_the_drilldown_counts_what_the_subnet_list_counts_in_each_vrf(admin, live):
    # The range defined in VRF blue as well, with a host and the same address
    # allocated there as in the global table.
    assert admin.post("/api/ipam/prefixes", json={"subnet": SUBNET, "vrf": "blue"}).status_code == 201
    resp = admin.post(
        f"/api/inventory/{live['edge']}/hosts",
        json={"hostname": "blue-cam-01", "ip_address": "192.0.2.80", "vrf_name": "blue"},
    )
    assert resp.status_code == 201, resp.text
    resp = admin.post(
        f"/api/ipam/subnets/{SUBNET}/allocations",
        json={"address": "192.0.2.30", "hostname": "nas-blue", "vrf_name": "blue"},
    )
    assert resp.status_code == 201, resp.text
    _, subnets = _overview(admin)
    for vrf in ("", "blue"):
        detail = admin.get(f"/api/ipam/subnets/{SUBNET}", params={"vrf": vrf}).json()
        row = subnets[(SUBNET, vrf)]
        assert {k: detail["summary"][k] for k in _AGREE} == {k: row[k] for k in _AGREE}, vrf
        assert {a["vrf_name"] for a in detail["allocations"] if a["source_type"] != "seen"} == {vrf}
    blue = subnets[(SUBNET, "blue")]
    # The host .80, the allocation .30 and the ARP row .50.
    assert (blue["in_use_address_count"], blue["unrecorded_address_count"], blue["external_allocation_count"]) == (
        3,
        1,
        1,
    )
    assert subnets[(SUBNET, "")]["in_use_address_count"] == 7


def test_mac_and_port_need_mac_tracking(admin, live):
    ipam_only = user_client(admin, "ipam-only", features=["ipam"])
    detail = ipam_only.get(f"/api/ipam/subnets/{SUBNET}").json()
    assert detail["mac_visible"] is False
    laptop = next(row for row in detail["allocations"] if row["ip_address"] == "192.0.2.4")
    assert laptop["last_seen"] and laptop["mac_address"] == "" and laptop["location"] is None
    lookup = ipam_only.get("/api/ipam/address/192.0.2.4").json()
    assert lookup["seen"]["last_seen"] and lookup["seen"]["mac_address"] == ""

    both = user_client(admin, "ipam-mac", features=["ipam", "mac-tracking"])
    detail = both.get(f"/api/ipam/subnets/{SUBNET}").json()
    assert detail["mac_visible"] is True
    laptop = next(row for row in detail["allocations"] if row["ip_address"] == "192.0.2.4")
    assert laptop["mac_address"] == _mac("04") and laptop["location"]["port_name"] == "Gi1/0/4"


def test_the_address_lookup_says_when_it_was_seen(admin, live):
    body = admin.get("/api/ipam/address/192.0.2.4").json()
    assert body["seen"]["ip_address"] == "192.0.2.4" and body["seen"]["mac_address"] == _mac("04")
    assert body["seen_window_days"] == SEEN_WINDOW_DAYS
    assert body["matched_subnet"]["unrecorded_address_count"] == 3
    assert admin.get("/api/ipam/address/192.0.2.41").json()["seen"] is None
    # In a VRF: that VRF's ARP rows (leases are global).
    assert admin.get("/api/ipam/address/192.0.2.50?vrf=blue").json()["seen"]["seen_via"] == ["arp"]
    assert admin.get("/api/ipam/address/192.0.2.60?vrf=blue").json()["seen"] is None
    assert admin.get("/api/ipam/address/192.0.2.60").json()["seen"]["dhcp_hostname"] == "phone-60"


def test_snapshots_count_seen_addresses_as_used(admin, live):
    row = asyncio.run(db_module.snapshot_subnet_utilization(SUBNET))
    # No VRF: every VRF's addresses, as for the hosts: .1 .4 .20 .30 .50 .60
    # .70 .205; the reserved .205 is used, not reserved again.
    assert row is not None and (row["used"], row["reserved"]) == (8, 9)
    assert asyncio.run(db_module.snapshot_subnet_utilization(SUBNET, "blue"))["used"] >= 1
    assert asyncio.run(db_module.snapshot_all_subnet_utilization()) >= 1
    latest = asyncio.run(db_module.list_subnet_utilization(SUBNET, ""))
    assert latest and all(r["used"] == 8 for r in latest if r["vrf_name"] == "")


_COUNTS = ("total", "used", "reserved", "pending", "free", "utilization_pct")


def test_the_one_pass_snapshot_stores_what_a_subnet_snapshot_does(admin, live):
    # A pending allocation as well, so every count has something in it.
    asyncio.run(db_module.allocate_next_ip(subnet=SUBNET))
    rows = asyncio.run(db_module.capture_subnet_utilization())
    pairs = {(r["subnet"], r["vrf_name"]): r for r in rows}
    assert {(SUBNET, ""), (SUBNET, "blue"), (V6_SUBNET, "")} <= set(pairs)
    assert pairs[(SUBNET, "")]["pending"] == 1 and pairs[(SUBNET, "")]["reserved"] == 9
    # The management addresses no known subnet holds: their guessed /24s.
    assert pairs[("198.51.100.0/24", "")]["inferred"] and pairs[("203.0.113.0/24", "")]["inferred"]
    assert not pairs[(SUBNET, "")]["inferred"]
    stored = {(r["subnet"], r["vrf_name"]): r for r in asyncio.run(db_module.list_subnet_utilization(limit=5000))}
    assert set(stored) == set(pairs)
    for (subnet, vrf), row in pairs.items():
        single = asyncio.run(db_module.snapshot_subnet_utilization(subnet, vrf))
        assert single is not None
        assert {k: single[k] for k in _COUNTS} == {k: stored[(subnet, vrf)][k] for k in _COUNTS}, (subnet, vrf)
        assert {k: single[k] for k in _COUNTS} == pytest.approx({k: row[k] for k in _COUNTS}), (subnet, vrf)


def test_the_one_pass_snapshot_reads_each_table_once(admin, live, monkeypatch):
    with statements_counted(monkeypatch, executemany=True) as before:
        few = asyncio.run(db_module.capture_subnet_utilization())
    for n in range(4):
        assert admin.post("/api/ipam/prefixes", json={"subnet": f"192.0.2.{128 + n * 16}/28"}).status_code == 201
    with statements_counted(monkeypatch, executemany=True) as after:
        more = asyncio.run(db_module.capture_subnet_utilization())
    assert len(more) == len(few) + 4
    # No statement per subnet: as many either way, and one batch insert.
    assert len(after) == len(before)
    assert sum("INSERT INTO ipam_subnet_utilization" in sql for sql in after) == 1


def test_address_patterns_hold_every_address_of_the_network():
    assert _address_pattern(ipaddress.ip_network("192.0.2.0/24")) == "192.0.2.%"
    assert _address_pattern(ipaddress.ip_network("192.0.2.128/25")) == "192.0.2.%"
    assert _address_pattern(ipaddress.ip_network("198.51.0.0/16")) == "198.51.%"
    assert _address_pattern(ipaddress.ip_network("192.0.2.7/32")) == "192.0.2.7"
    assert _address_pattern(ipaddress.ip_network("0.0.0.0/0")) == "%"
    assert _address_pattern(ipaddress.ip_network("2001:db8::/32")) == "%:%"


def test_the_seen_index_lists_a_range_per_vrf():
    pairs = [("", ipaddress.ip_address(a)) for a in ("192.0.2.1", "192.0.2.9", "198.51.100.1", "2001:db8::1")]
    pairs.append(("blue", ipaddress.ip_address("192.0.2.5")))
    index = _SeenIndex(pairs)
    first, last = int(ipaddress.ip_address("192.0.2.0")), int(ipaddress.ip_address("192.0.2.255"))
    assert len(index.within(4, first, last, "")) == 2
    assert len(index.within(4, first, last)) == 3
    assert index.within(6, first, last) == []
