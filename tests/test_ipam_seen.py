"""IPAM's live addresses: the addresses ARP and NDP tables, DHCP leases,
Meraki clients and cloud resources saw or held in the last SEEN_WINDOW_DAYS
days, counted in the subnet list, the subnet drill-down, the address
lookup, next-IP and the utilization snapshots.

Every name, address, MAC and serial below is invented test data; the cloud
sample accounts are the bundled demo data (``sample.py``).
"""

from __future__ import annotations

import asyncio
import ipaddress
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import routes.database as db_module
from netcontrol import app as app_module
from netcontrol.integrations.aws.sample import build_sample as build_aws_sample
from netcontrol.integrations.azure.sample import build_sample as build_azure_sample
from netcontrol.integrations.cloud_addresses import ADDRESS_HOLDER_TYPES, held_addresses
from netcontrol.integrations.cloud_alerts import utc_text
from netcontrol.integrations.gcp.sample import build_sample as build_gcp_sample
from netcontrol.integrations.meraki.clients import client_records
from netcontrol.routes import state
from netcontrol.routes.meraki_topology import SAMPLE_AWS_NAME, SAMPLE_AZURE_NAME, SAMPLE_GCP_NAME
from routes.db.ipam import SEEN_WINDOW_DAYS, _address_pattern, _json_address_pattern, _SeenIndex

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


async def _never(_loop_fn) -> None:
    """Stands in for ``_start_jittered``: the delayed background loops never
    start, so their statements are not counted with a route's or a snapshot's."""
    return None


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    monkeypatch.setattr(app_module, "_start_jittered", _never)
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


def _stamp(ago: timedelta) -> str:
    """A ``meraki_clients`` time (UTC ``YYYY-MM-DD HH:MM:SS``) ``ago`` before now."""
    return (datetime.now(UTC) - ago).strftime("%Y-%m-%d %H:%M:%S")


def _client(ip: str, mac: str, ago: timedelta = timedelta(hours=1), **fields) -> dict:
    """A Meraki client record (``client_records``' shape) Meraki last saw
    ``ago`` before now: a wired client of switch branch-ms-01 with no IPv6
    address unless ``fields`` say otherwise."""
    record = {
        "network_id": "N_100",
        "network_name": "Example branch",
        "mac_address": mac,
        "ip_address": ip,
        "ip6_address": "",
        "vlan": 10,
        "device_serial": "Q2AA-0000-0001",
        "device_name": "branch-ms-01",
        "port_name": "5",
        "description": "",
        "manufacturer": "",
        "ssid": "",
        "status": "Online",
        "first_seen": _stamp(ago),
        "last_seen": _stamp(ago),
    }
    record.update(fields)
    return record


async def _meraki_clients(org_name: str, clients: list[dict]) -> None:
    """Store ``clients`` as a Meraki collection of an invented organization would."""
    org = await db_module.create_meraki_org(org_name, org_id=org_name.lower().replace(" ", "-"))
    assert org is not None
    assert await db_module.upsert_meraki_clients(org["id"], clients) == len(clients)


@pytest.fixture
def clients(live) -> dict[str, str]:
    """Meraki clients beside the live fixture's sightings: a wired kiosk
    (.110), a stale (.111) and an address-less one, a wireless tablet on an
    AP with no name (.112), one address two organizations both use (.113,
    the second's client the newer), and the allocation .30 that an ARP
    table saw too, its MAC learned on an inventory switch port."""
    newer = _stamp(timedelta(minutes=1))
    asyncio.run(
        _meraki_clients(
            "Example Branches",
            [
                _client("192.0.2.110", _mac("a0"), description="kiosk-110"),
                _client("192.0.2.111", _mac("a1"), timedelta(days=SEEN_WINDOW_DAYS + 1), description="stale-111"),
                _client("", _mac("a2"), description="no-address"),
                _client(
                    "192.0.2.112",
                    _mac("a3"),
                    description="tablet-112",
                    device_serial="Q2AA-0000-0002",
                    device_name="",
                    port_name="",
                    ssid="Example-Guest",
                    vlan=20,
                ),
                _client("192.0.2.113", _mac("a4"), timedelta(hours=2), description="old-113"),
                _client("192.0.2.30", _mac("30"), description="nas-client"),
            ],
        )
    )
    asyncio.run(
        _meraki_clients(
            "Example Stores",
            [
                _client(
                    "192.0.2.113",
                    _mac("a5"),
                    last_seen=newer,
                    network_id="N_900",
                    description="new-113",
                    device_name="store-ms-09",
                    device_serial="Q2AA-0000-0009",
                    port_name="12",
                ),
            ],
        )
    )
    asyncio.run(db_module.upsert_mac_entry(live["core_sw"], _mac("30"), 10, "Gi1/0/30"))
    asyncio.run(db_module.record_mac_history(_mac("30"), live["core_sw"], "Gi1/0/30", 10))
    return {"newer": newer}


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
    # The same range in VRF blue holds blue's address only; its SVI's
    # address .1, which nothing records or sees, is in use there too.
    blue = subnets[(SUBNET, "blue")]
    assert (blue["seen_address_count"], blue["unrecorded_address_count"], blue["in_use_address_count"]) == (1, 1, 2)
    assert blue["available_address_count"] == 254 - 10 - 2
    # NDP: an IPv6 address in the /64; the link-local one in no subnet.
    v6 = subnets[(V6_SUBNET, "")]
    assert (v6["seen_address_count"], v6["unrecorded_address_count"]) == (1, 1)
    assert not any(key[0].startswith("fe80") for key in subnets)
    assert summary["seen_window_days"] == SEEN_WINDOW_DAYS
    assert (summary["seen_address_count"], summary["unrecorded_address_count"]) == (9, 5)


def test_the_overview_reads_each_source_once(admin, live, monkeypatch):
    asyncio.run(_meraki_clients("Example Count Org", [_client("192.0.2.99", _mac("99"))]))
    with statements_counted(monkeypatch) as before:
        _overview(admin)
    asyncio.run(
        _sightings(
            arp=[(live["core_sw"], f"192.0.2.{n}", _mac(f"{n:02x}"), "", False) for n in range(100, 150)],
            leases=[(f"192.0.2.{n}", _mac(f"{n:02x}"), f"pc-{n}", "active", False) for n in range(150, 180)],
        )
    )
    asyncio.run(
        _meraki_clients("Example Count Org 2", [_client(f"192.0.2.{n}", _mac(f"{n:02x}")) for n in range(180, 190)])
    )
    with statements_counted(monkeypatch) as after:
        _, subnets = _overview(admin)
    assert subnets[(SUBNET, "")]["seen_address_count"] == 7 + 1 + 80 + 10
    # No query per address or per subnet: as many statements either way.
    assert len(after) == len(before)
    assert sum("arp_table" in sql for sql in after) == 1
    assert sum("dhcp_leases" in sql for sql in after) == 1
    assert sum("meraki_clients" in sql for sql in after) == 1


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
    # The ARP row .50 and the SVI's own address .1, which nothing records.
    assert summary["in_use_address_count"] == 2
    assert summary["available_address_count"] == 254 - 10 - 2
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
    # The host .80, the allocation .30, the ARP row .50 and the SVI's address .1.
    assert (blue["in_use_address_count"], blue["unrecorded_address_count"], blue["external_allocation_count"]) == (
        4,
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


def test_the_one_pass_snapshot_stores_what_a_subnet_snapshot_does(admin, live, clients):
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


def test_the_one_pass_snapshot_reads_each_table_once(admin, live, clients, monkeypatch):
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
    for table in ("arp_table", "dhcp_leases", "meraki_clients"):
        assert sum(table in sql for sql in after) == 1, table
    # The eight addresses of test_snapshots_count_seen_addresses_as_used and
    # the fresh Meraki clients .110, .112 and .113 (.30 was used already).
    assert {(r["subnet"], r["vrf_name"]): r for r in more}[(SUBNET, "")]["used"] == 8 + 3


def test_address_patterns_hold_every_address_of_the_network():
    assert _address_pattern(ipaddress.ip_network("192.0.2.0/24")) == "192.0.2.%"
    assert _address_pattern(ipaddress.ip_network("192.0.2.128/25")) == "192.0.2.%"
    assert _address_pattern(ipaddress.ip_network("198.51.0.0/16")) == "198.51.%"
    assert _address_pattern(ipaddress.ip_network("192.0.2.7/32")) == "192.0.2.7"
    assert _address_pattern(ipaddress.ip_network("0.0.0.0/0")) == "%"
    assert _address_pattern(ipaddress.ip_network("2001:db8::/32")) == "%:%"
    # In a cloud resource's metadata JSON an address is a quoted string.
    assert _json_address_pattern(ipaddress.ip_network("192.0.2.0/24")) == '%"192.0.2.%'
    assert _json_address_pattern(ipaddress.ip_network("192.0.2.7/32")) == '%"192.0.2.7"%'


def test_the_seen_index_lists_a_range_per_vrf():
    pairs = [("", ipaddress.ip_address(a)) for a in ("192.0.2.1", "192.0.2.9", "198.51.100.1", "2001:db8::1")]
    pairs.append(("blue", ipaddress.ip_address("192.0.2.5")))
    index = _SeenIndex(pairs)
    first, last = int(ipaddress.ip_address("192.0.2.0")), int(ipaddress.ip_address("192.0.2.255"))
    assert len(index.within(4, first, last, "")) == 2
    assert len(index.within(4, first, last)) == 3
    assert index.within(6, first, last) == []


# ── Meraki clients ───────────────────────────────────────────────────────────


def test_meraki_clients_count_as_seen_in_the_global_table(admin, live, clients):
    summary, subnets = _overview(admin)
    sub = subnets[(SUBNET, "")]
    # The seven of test_the_overview_counts_seen_unrecorded_and_in_use and the
    # fresh clients .110, .112 and .113 (one address, two organizations); not
    # the stale .111 or the client without an address; .30 was seen already.
    assert sub["seen_address_count"] == 7 + 3
    assert sub["unrecorded_address_count"] == 3 + 3
    assert sub["in_use_address_count"] == 7 + 3
    assert sub["available_address_count"] == 254 - 10 - 9
    assert sub["utilization_pct"] == round(10 / 254 * 100, 1)
    # A Meraki client has no VRF: blue's row is as it was.
    blue = subnets[(SUBNET, "blue")]
    assert (blue["seen_address_count"], blue["unrecorded_address_count"], blue["in_use_address_count"]) == (1, 1, 2)
    assert (summary["seen_address_count"], summary["unrecorded_address_count"]) == (9 + 3, 5 + 3)


def test_the_drilldown_names_a_meraki_client_and_where_meraki_saw_it(admin, live, clients, monkeypatch):
    with statements_counted(monkeypatch) as statements:
        resp = admin.get(f"/api/ipam/subnets/{SUBNET}")
    assert resp.status_code == 200, resp.text
    assert sum("meraki_clients" in sql for sql in statements) == 1
    detail = resp.json()
    rows = {row["ip_address"]: row for row in detail["allocations"]}
    assert sorted(ip for ip, row in rows.items() if row["source_type"] == "seen") == [
        "192.0.2.110",
        "192.0.2.112",
        "192.0.2.113",
        "192.0.2.4",
        "192.0.2.60",
        "192.0.2.70",
    ]
    kiosk = rows["192.0.2.110"]
    assert (kiosk["hostname"], kiosk["seen_via"], kiosk["mac_address"]) == ("kiosk-110", ["meraki"], _mac("a0"))
    assert kiosk["location"] == {
        "host_id": None,
        "hostname": "branch-ms-01",
        "port_name": "5",
        "vlan": 10,
        "last_seen": kiosk["last_seen"],
    }
    assert kiosk["lease"] is None
    # A wireless client on an AP with no name: its serial and SSID.
    tablet = rows["192.0.2.112"]
    assert tablet["hostname"] == "tablet-112"
    assert (tablet["location"]["hostname"], tablet["location"]["port_name"], tablet["location"]["vlan"]) == (
        "Q2AA-0000-0002",
        "SSID Example-Guest",
        20,
    )
    # One address two organizations use: the newer client names it.
    shared = rows["192.0.2.113"]
    assert (shared["hostname"], shared["mac_address"], shared["last_seen"]) == ("new-113", _mac("a5"), clients["newer"])
    assert (shared["location"]["hostname"], shared["location"]["port_name"]) == ("store-ms-09", "12")
    # Seen in an ARP table too: both, and the inventory switch port stays.
    nas = rows["192.0.2.30"]
    assert nas["source_type"] == "local" and nas["seen_via"] == ["arp", "meraki"]
    assert (nas["location"]["host_id"], nas["location"]["hostname"], nas["location"]["port_name"]) == (
        live["core_sw"],
        "core-sw-01",
        "Gi1/0/30",
    )
    # A DHCP lease still names the address it holds.
    assert rows["192.0.2.4"]["hostname"] == "laptop-04"
    assert "192.0.2.111" not in rows
    summary = detail["summary"]
    assert (summary["seen_address_count"], summary["unrecorded_address_count"]) == (10, 6)
    assert "192.0.2.110" not in detail["available_preview"]

    # Without MAC tracking: the name and when, no MAC and no device.
    ipam_only = user_client(admin, "ipam-only-meraki", features=["ipam"])
    rows = {row["ip_address"]: row for row in ipam_only.get(f"/api/ipam/subnets/{SUBNET}").json()["allocations"]}
    kiosk = rows["192.0.2.110"]
    assert (kiosk["hostname"], kiosk["seen_via"]) == ("kiosk-110", ["meraki"]) and kiosk["last_seen"]
    assert kiosk["mac_address"] == "" and kiosk["location"] is None


def test_meraki_clients_stay_out_of_a_named_vrf_and_a_scoped_view(admin, live, clients):
    blue = admin.get(f"/api/ipam/subnets/{SUBNET}", params={"vrf": "blue"}).json()
    assert [row["ip_address"] for row in blue["allocations"]] == ["192.0.2.50"]
    assert blue["summary"]["seen_address_count"] == 1
    assert admin.get("/api/ipam/address/192.0.2.110?vrf=blue").json()["seen"] is None
    reader = user_client(admin, "live-reader-meraki", features=["ipam", "mac-tracking"], read_groups=[live["core"]])
    _, subnets = _overview(reader)
    assert subnets[(SUBNET, "")]["seen_address_count"] == 5
    detail = reader.get(f"/api/ipam/subnets/{SUBNET}").json()
    assert not {"192.0.2.110", "192.0.2.112", "192.0.2.113"} & {row["ip_address"] for row in detail["allocations"]}
    assert all("meraki" not in row["seen_via"] for row in detail["allocations"])
    assert reader.get("/api/ipam/address/192.0.2.110").json()["seen"] is None


def test_the_address_lookup_reports_a_meraki_client(admin, live, clients):
    body = admin.get("/api/ipam/address/192.0.2.110").json()
    seen = body["seen"]
    assert seen["seen_via"] == ["meraki"] and seen["client_name"] == "kiosk-110" and seen["dhcp_hostname"] == ""
    assert seen["mac_address"] == _mac("a0") and seen["location"]["hostname"] == "branch-ms-01"
    assert "client_location" not in seen
    assert body["matched_subnet"]["unrecorded_address_count"] == 6
    assert admin.get("/api/ipam/address/192.0.2.111").json()["seen"] is None


def test_next_ip_skips_an_address_a_meraki_client_holds(admin, live):
    asyncio.run(
        _meraki_clients(
            "Example Next Org",
            [
                _client("192.0.2.2", _mac("b2"), description="phone-2"),
                _client("192.0.2.3", _mac("b3"), timedelta(days=SEEN_WINDOW_DAYS + 1), description="gone-3"),
            ],
        )
    )
    assert admin.get(f"/api/ipam/subnets/{SUBNET}").json()["available_preview"][0] == "192.0.2.3"
    assert asyncio.run(db_module.allocate_next_ip(subnet=SUBNET))["address"] == "192.0.2.3"
    # In VRF blue a Meraki client (no VRF) takes no address.
    blue = admin.get(f"/api/ipam/subnets/{SUBNET}", params={"vrf": "blue"}).json()
    assert "192.0.2.2" in blue["available_preview"]


def test_snapshots_count_meraki_clients_as_used(admin, live, clients):
    row = asyncio.run(db_module.snapshot_subnet_utilization(SUBNET))
    # The eight of test_snapshots_count_seen_addresses_as_used and .110, .112, .113.
    assert row is not None and (row["used"], row["reserved"]) == (8 + 3, 9)
    # VRF blue: the allocation .30 (no VRF) and blue's .50; no Meraki client.
    assert asyncio.run(db_module.snapshot_subnet_utilization(SUBNET, "blue"))["used"] == 2


# ── Meraki clients' IPv6 addresses ───────────────────────────────────────────


def _v6(host: str) -> str:
    """An address of the live fixture's /64 (``V6_SUBNET``)."""
    return f"2001:db8:0:10::{host}"


@pytest.fixture
def v6_clients(live) -> None:
    """Meraki clients with a global IPv6 address (Meraki's ``ip6``) in the
    live fixture's /64: a dual-stack kiosk (192.0.2.120 and ::120), a
    wireless phone with an IPv6 address only (::121), a stale one (::122),
    one with the address the NDP row ::40 has, and one with ::41, which an
    ARP row of the core switch spells out in full; and, read through
    ``client_records``, a client whose IPv6 addresses are link-local only."""
    asyncio.run(_sightings(arp=[(live["core_sw"], "2001:DB8:0:10:0:0:0:41", _mac("41"), "", False)], leases=[]))
    link_local = client_records(
        {
            "networks_detail": {
                "N_100": {
                    "clients": [
                        {"mac": _mac("b9"), "ip6": "fe80::b9", "ip6Local": "fe80::1:b9", "description": "ll-only"}
                    ]
                }
            }
        }
    )
    asyncio.run(
        _meraki_clients(
            "Example Dual Stack",
            [
                _client("192.0.2.120", _mac("b0"), description="dual-120", ip6_address=_v6("120")),
                _client(
                    "",
                    _mac("b1"),
                    description="phone-121",
                    ip6_address=_v6("121"),
                    device_serial="Q2AA-0000-0002",
                    device_name="",
                    port_name="",
                    ssid="Example-Staff",
                ),
                _client(
                    "",
                    _mac("b2"),
                    timedelta(days=SEEN_WINDOW_DAYS + 1),
                    description="stale-122",
                    ip6_address=_v6("122"),
                ),
                _client("", _mac("b3"), description="ndp-40", ip6_address=_v6("40")),
                _client("", _mac("41"), description="arp-41", ip6_address=_v6("41")),
                *link_local,
            ],
        )
    )


def test_meraki_clients_count_their_ipv6_addresses_as_seen(admin, live, v6_clients):
    summary, subnets = _overview(admin)
    v6 = subnets[(V6_SUBNET, "")]
    # The NDP row ::40 (a client has it too: one address), ::41 (an ARP row in
    # another spelling and a client: one), ::120 and the IPv6-only ::121; not
    # the stale ::122 or a link-local address. In use: those and the SVI's ::1.
    assert (v6["seen_address_count"], v6["unrecorded_address_count"], v6["in_use_address_count"]) == (4, 4, 5)
    assert not any(key[0].startswith("fe80") for key in subnets)
    # The dual-stack client's IPv4 address is seen in its own subnet.
    sub = subnets[(SUBNET, "")]
    assert (sub["seen_address_count"], sub["unrecorded_address_count"]) == (7 + 1, 3 + 1)
    assert (summary["seen_address_count"], summary["unrecorded_address_count"]) == (9 + 4, 5 + 4)
    # The link-local only client is stored without an IPv6 address.
    (stored,) = asyncio.run(db_module.search_meraki_clients("ll-only"))
    assert (stored["ip_address"], stored["ip6_address"]) == ("", "")


def test_the_drilldown_of_an_ipv6_subnet_names_its_meraki_clients(admin, live, v6_clients, monkeypatch):
    with statements_counted(monkeypatch) as statements:
        resp = admin.get(f"/api/ipam/subnets/{V6_SUBNET}")
    assert resp.status_code == 200, resp.text
    assert sum("meraki_clients" in sql for sql in statements) == 1
    detail = resp.json()
    seen = [row for row in detail["allocations"] if row["source_type"] == "seen"]
    assert sorted(row["ip_address"] for row in seen) == sorted(_v6(n) for n in ("120", "121", "40", "41"))
    rows = {row["ip_address"]: row for row in seen}
    dual = rows[_v6("120")]
    assert (dual["hostname"], dual["seen_via"], dual["mac_address"]) == ("dual-120", ["meraki"], _mac("b0"))
    assert dual["location"] == {
        "host_id": None,
        "hostname": "branch-ms-01",
        "port_name": "5",
        "vlan": 10,
        "last_seen": dual["last_seen"],
    }
    # Its IPv4 address is an entry of its own with the same name, MAC and place.
    v4 = next(
        r for r in admin.get(f"/api/ipam/subnets/{SUBNET}").json()["allocations"] if r["ip_address"] == "192.0.2.120"
    )
    assert {k: v4[k] for k in ("hostname", "seen_via", "mac_address", "location", "last_seen")} == {
        k: dual[k] for k in ("hostname", "seen_via", "mac_address", "location", "last_seen")
    }
    phone = rows[_v6("121")]
    assert (phone["hostname"], phone["location"]["hostname"], phone["location"]["port_name"]) == (
        "phone-121",
        "Q2AA-0000-0002",
        "SSID Example-Staff",
    )
    # Seen by NDP or ARP and by a Meraki client: one row each, the ARP MAC.
    assert rows[_v6("40")]["seen_via"] == ["arp", "meraki"] and rows[_v6("40")]["hostname"] == "ndp-40"
    assert rows[_v6("41")]["seen_via"] == ["arp", "meraki"] and rows[_v6("41")]["mac_address"] == _mac("41")
    assert (detail["summary"]["seen_address_count"], detail["summary"]["unrecorded_address_count"]) == (4, 4)


def test_the_address_lookup_reports_a_meraki_clients_ipv6_address(admin, live, v6_clients):
    for spelling in (_v6("121"), "2001:DB8:0:10:0:0:0:121"):
        body = admin.get(f"/api/ipam/address/{spelling}").json()
        seen = body["seen"]
        assert (seen["ip_address"], seen["seen_via"], seen["client_name"]) == (_v6("121"), ["meraki"], "phone-121")
        assert seen["mac_address"] == _mac("b1") and seen["location"]["port_name"] == "SSID Example-Staff"
        assert body["matched_subnet"]["subnet"] == V6_SUBNET
    assert admin.get(f"/api/ipam/address/{_v6('122')}").json()["seen"] is None
    rows = asyncio.run(db_module.get_seen_addresses(V6_SUBNET))
    assert [row["ip_address"] for row in rows] == [_v6(n) for n in ("40", "41", "120", "121")]


def test_ipv6_meraki_clients_stay_out_of_a_named_vrf_and_a_scoped_view(admin, live, v6_clients):
    assert admin.get(f"/api/ipam/address/{_v6('121')}?vrf=blue").json()["seen"] is None
    blue = admin.get(f"/api/ipam/subnets/{V6_SUBNET}", params={"vrf": "blue"}).json()
    assert blue["allocations"] == [] and blue["summary"]["seen_address_count"] == 0
    reader = user_client(admin, "live-reader-v6", features=["ipam", "mac-tracking"], read_groups=[live["core"]])
    _, subnets = _overview(reader)
    # The core switch's NDP and ARP rows ::40 and ::41 only.
    assert subnets[(V6_SUBNET, "")]["seen_address_count"] == 2
    detail = reader.get(f"/api/ipam/subnets/{V6_SUBNET}").json()
    assert sorted(row["ip_address"] for row in detail["allocations"]) == [_v6("40"), _v6("41")]
    assert all("meraki" not in row["seen_via"] for row in detail["allocations"])
    assert reader.get(f"/api/ipam/address/{_v6('121')}").json()["seen"] is None


def test_next_ip_skips_an_ipv6_address_a_meraki_client_holds(admin, live):
    v6_next = "2001:db8:0:20::/64"
    assert admin.post("/api/ipam/prefixes", json={"subnet": v6_next}).status_code == 201
    asyncio.run(
        _meraki_clients(
            "Example Next V6 Org",
            [
                _client("", _mac("c1"), description="phone-v6-1", ip6_address="2001:db8:0:20::1"),
                _client(
                    "",
                    _mac("c2"),
                    timedelta(days=SEEN_WINDOW_DAYS + 1),
                    description="gone-v6-2",
                    ip6_address="2001:db8:0:20::2",
                ),
            ],
        )
    )
    assert admin.get(f"/api/ipam/subnets/{v6_next}").json()["available_preview"][0] == "2001:db8:0:20::2"
    assert asyncio.run(db_module.allocate_next_ip(subnet=v6_next))["address"] == "2001:db8:0:20::2"
    # In VRF blue a Meraki client (no VRF) takes no address.
    blue = admin.get(f"/api/ipam/subnets/{v6_next}", params={"vrf": "blue"}).json()
    assert "2001:db8:0:20::1" in blue["available_preview"]


def test_snapshots_count_ipv6_meraki_clients_as_used(admin, live, v6_clients):
    row = asyncio.run(db_module.snapshot_subnet_utilization(V6_SUBNET))
    # ::40, ::41, ::120 and ::121.
    assert row is not None and row["used"] == 4
    one_pass = {(r["subnet"], r["vrf_name"]): r for r in asyncio.run(db_module.capture_subnet_utilization())}
    assert one_pass[(V6_SUBNET, "")]["used"] == 4
    assert one_pass[(SUBNET, "")]["used"] == 8 + 1


# ── Cloud resources ──────────────────────────────────────────────────────────

CLOUD_SUBNET = "192.0.2.128/26"


def _cloud_resource(
    provider: str, name: str, resource_type: str, metadata: dict, ago: timedelta | None = None, cidr: str = ""
) -> dict:
    """A resource as a cloud discovery stores it; ``ago``: discovered that
    long before now (left out: by this discovery)."""
    record: dict[str, Any] = {
        "provider": provider,
        "resource_uid": f"{provider}:{resource_type}:{name}",
        "resource_type": resource_type,
        "name": name,
        "cidr": cidr,
        "status": "running",
        "metadata": metadata,
    }
    if ago is not None:
        record["updated_at"] = (datetime.now(UTC) - ago).isoformat()
    return record


async def _cloud_account(provider: str, name: str, resources: list[dict]) -> None:
    """Store ``resources`` as a discovery of an invented ``provider`` account would."""
    account = await db_module.create_cloud_account(
        provider=provider, name=name, account_identifier=name.lower().replace(" ", "-")
    )
    assert account is not None
    assert (await db_module.replace_cloud_discovery_snapshot(account["id"], resources=resources))["ok"]


@pytest.fixture
def cloud(live) -> dict[str, str]:
    """Cloud accounts beside the live fixture's sightings. Example AWS: the
    subnet 192.0.2.128/26 (``CLOUD_SUBNET``); instance web-01, eth0 .129
    (MAC d0) and eth1 .10 and .70 (MAC d2; an ARP table saw .70 as well),
    with a public and a link-local address; old-01 (.130), discovered
    longer ago than the window; NAT gateway nat-01 (.140); cache-01 (.133),
    discovered two hours ago; a customer gateway (an on-premises address).
    Example Azure: VM app-01 with .133 too, discovered a minute ago (its MAC
    as Azure writes it), and 2001:db8:0:10::c1. Example GCP: instance db-01
    (.150) with an alias range."""
    newer = datetime.now(UTC) - timedelta(minutes=1)
    asyncio.run(
        _cloud_account(
            "aws",
            "Example AWS",
            [
                _cloud_resource("aws", "app-subnet", "subnet", {"vpc_id": "vpc-0example1"}, cidr=CLOUD_SUBNET),
                _cloud_resource(
                    "aws",
                    "web-01",
                    "instance",
                    {
                        "private_ip": "192.0.2.129",
                        "public_ip": "203.0.113.50",
                        "interfaces": [
                            {
                                "id": "eni-0ex1",
                                "mac": _mac("d0"),
                                "private_ips": ["192.0.2.129"],
                                "public_ips": ["203.0.113.50"],
                            },
                            {
                                "id": "eni-0ex2",
                                "mac": _mac("d2"),
                                "private_ips": ["192.0.2.10", "192.0.2.70", "fe80::5"],
                            },
                        ],
                    },
                ),
                _cloud_resource(
                    "aws",
                    "old-01",
                    "instance",
                    {"private_ip": "192.0.2.130", "interfaces": [{"mac": _mac("d3"), "private_ips": ["192.0.2.130"]}]},
                    timedelta(days=SEEN_WINDOW_DAYS + 1),
                ),
                _cloud_resource(
                    "aws", "nat-01", "nat_gateway", {"private_ips": ["192.0.2.140"], "public_ips": ["203.0.113.40"]}
                ),
                _cloud_resource(
                    "aws",
                    "cache-01",
                    "instance",
                    {"private_ip": "192.0.2.133", "interfaces": [{"mac": _mac("d4"), "private_ips": ["192.0.2.133"]}]},
                    timedelta(hours=2),
                ),
                _cloud_resource("aws", "cgw-01", "customer_gateway", {"ip_address": "192.0.2.170"}),
            ],
        )
    )
    azure_vm = _cloud_resource(
        "azure",
        "app-01",
        "vm",
        {
            "private_ip": "192.0.2.133",
            "interfaces": [
                {"name": "app-01-nic0", "mac": "00-00-5E-00-53-D5", "private_ips": ["192.0.2.133", "2001:db8:0:10::c1"]}
            ],
        },
    )
    azure_vm["updated_at"] = newer.isoformat()
    asyncio.run(_cloud_account("azure", "Example Azure", [azure_vm]))
    gcp_instance = {
        "private_ip": "192.0.2.150",
        "interfaces": [{"name": "nic0", "private_ips": ["192.0.2.150"], "alias_ranges": ["192.0.2.160/28"]}],
    }
    asyncio.run(_cloud_account("gcp", "Example GCP", [_cloud_resource("gcp", "db-01", "instance", gcp_instance)]))
    return {"newer": utc_text(newer)}


def _cloud_reads(statements: list[str]) -> int:
    """The statements of a list that read the cloud resources holding seen addresses."""
    return sum("cloud_resources" in sql and "cr.updated_at" in sql for sql in statements)


def test_cloud_resources_count_as_seen_in_the_global_table(admin, live, cloud):
    summary, subnets = _overview(admin)
    # The seven of test_the_overview_counts_seen_unrecorded_and_in_use and
    # web-01's .10 (its .70 an ARP table saw already; its .129 is in the
    # more specific cloud subnet).
    sub = subnets[(SUBNET, "")]
    assert (sub["seen_address_count"], sub["unrecorded_address_count"], sub["in_use_address_count"]) == (8, 4, 8)
    assert sub["available_address_count"] == 254 - 10 - 7
    # The cloud subnet: web-01's .129, .133 (two accounts: one address),
    # nat-01's .140 and db-01's .150; not old-01's .130 (too long ago).
    cloud_sub = subnets[(CLOUD_SUBNET, "")]
    assert (cloud_sub["seen_address_count"], cloud_sub["unrecorded_address_count"]) == (4, 4)
    assert cloud_sub["in_use_address_count"] == 4 and cloud_sub["utilization_pct"] == round(4 / 62 * 100, 1)
    # A cloud resource has no VRF: blue's row is as it was.
    blue = subnets[(SUBNET, "blue")]
    assert (blue["seen_address_count"], blue["unrecorded_address_count"], blue["in_use_address_count"]) == (1, 1, 2)
    # app-01's IPv6 address beside the NDP row ::40.
    v6 = subnets[(V6_SUBNET, "")]
    assert (v6["seen_address_count"], v6["unrecorded_address_count"]) == (2, 2)
    assert (summary["seen_address_count"], summary["unrecorded_address_count"]) == (9 + 6, 5 + 6)
    # Counted whether or not the list shows the cloud subnets.
    body = admin.get("/api/ipam/overview", params={"include_cloud": "false"}).json()
    rows = {(s["subnet"], s["vrf_name"] or ""): s for s in body["subnets"]}
    assert (CLOUD_SUBNET, "") not in rows and rows[(SUBNET, "")]["seen_address_count"] == 8 + 4


def test_cloud_resources_are_read_once_per_call(admin, live, cloud, monkeypatch):
    # The first call after an account changes builds the cloud topology
    # entries the list reads (then cached): not counted.
    _overview(admin)
    with statements_counted(monkeypatch) as before:
        _overview(admin)
    more = [_cloud_resource("aws", f"more-{n}", "instance", {"private_ip": f"192.0.2.{171 + n}"}) for n in range(20)]
    asyncio.run(_cloud_account("aws", "Example AWS More", more))
    _overview(admin)
    with statements_counted(monkeypatch) as after:
        _, subnets = _overview(admin)
    assert subnets[(CLOUD_SUBNET, "")]["seen_address_count"] == 4 + 20
    # No query per resource, account or subnet: as many statements either way.
    assert len(after) == len(before)
    assert _cloud_reads(after) == 1
    with statements_counted(monkeypatch) as statements:
        assert admin.get(f"/api/ipam/subnets/{CLOUD_SUBNET}").status_code == 200
    assert _cloud_reads(statements) == 1
    with statements_counted(monkeypatch, executemany=True) as statements:
        asyncio.run(db_module.capture_subnet_utilization())
    assert _cloud_reads(statements) == 1


def test_the_drilldown_names_the_cloud_resource_that_holds_an_address(admin, live, cloud):
    detail = admin.get(f"/api/ipam/subnets/{CLOUD_SUBNET}").json()
    rows = {row["ip_address"]: row for row in detail["allocations"]}
    assert sorted(rows) == ["192.0.2.129", "192.0.2.133", "192.0.2.140", "192.0.2.150"]
    assert {row["source_type"] for row in rows.values()} == {"seen"}
    web = rows["192.0.2.129"]
    assert (web["hostname"], web["seen_via"], web["mac_address"]) == ("web-01", ["cloud"], _mac("d0"))
    assert web["cloud"] == {
        "provider": "aws",
        "resource_type": "instance",
        "name": "web-01",
        "account_name": "Example AWS",
    }
    assert web["location"] is None and web["lease"] is None and web["last_seen"]
    # Two accounts hold .133: one row, the newer resource names it, with its
    # interface's MAC in the usual form.
    shared = rows["192.0.2.133"]
    assert (shared["hostname"], shared["mac_address"], shared["last_seen"]) == (
        "app-01",
        "00:00:5e:00:53:d5",
        cloud["newer"],
    )
    assert (shared["cloud"]["provider"], shared["cloud"]["resource_type"], shared["cloud"]["account_name"]) == (
        "azure",
        "vm",
        "Example Azure",
    )
    # No MAC where the provider gives none.
    nat = rows["192.0.2.140"]
    assert (nat["hostname"], nat["cloud"]["resource_type"], nat["mac_address"]) == ("nat-01", "nat_gateway", "")
    assert rows["192.0.2.150"]["cloud"]["provider"] == "gcp"
    # old-01's address is free again: the first one of the preview.
    assert detail["available_preview"][0] == "192.0.2.130"
    assert detail["summary"]["seen_address_count"] == detail["summary"]["unrecorded_address_count"] == 4
    assert [c["name"] for c in detail["cloud_resources"]] == ["app-subnet"]

    rows = {row["ip_address"]: row for row in admin.get(f"/api/ipam/subnets/{SUBNET}").json()["allocations"]}
    # web-01's second interface: named after it, with that interface's MAC.
    second = rows["192.0.2.10"]
    assert (second["source_type"], second["hostname"], second["mac_address"]) == ("seen", "web-01", _mac("d2"))
    # Seen in an ARP table too: both, the ARP MAC, and the cloud holder.
    both = rows["192.0.2.70"]
    assert both["seen_via"] == ["arp", "cloud"] and both["mac_address"] == _mac("70")
    assert both["cloud"]["name"] == "web-01"
    # Seen by no cloud resource: none.
    assert rows["192.0.2.4"]["cloud"] is None and rows["192.0.2.20"]["cloud"] is None

    # Without MAC tracking: the holder and when, no MAC.
    ipam_only = user_client(admin, "ipam-only-cloud", features=["ipam"])
    rows = {r["ip_address"]: r for r in ipam_only.get(f"/api/ipam/subnets/{CLOUD_SUBNET}").json()["allocations"]}
    web = rows["192.0.2.129"]
    assert (web["hostname"], web["cloud"]["name"], web["mac_address"], web["location"]) == (
        "web-01",
        "web-01",
        "",
        None,
    )


def test_the_address_lookup_reports_a_cloud_resource(admin, live, cloud):
    body = admin.get("/api/ipam/address/192.0.2.129").json()
    seen = body["seen"]
    assert (seen["seen_via"], seen["mac_address"], seen["location"]) == (["cloud"], _mac("d0"), None)
    assert seen["cloud"] == {
        "provider": "aws",
        "resource_type": "instance",
        "name": "web-01",
        "account_name": "Example AWS",
    }
    assert "client_location" not in seen
    v6 = admin.get("/api/ipam/address/2001:db8:0:10::c1").json()["seen"]
    assert (v6["cloud"]["name"], v6["mac_address"]) == ("app-01", "00:00:5e:00:53:d5")
    # Never a public, link-local, stale, alias range or on-premises address.
    for address in ("203.0.113.50", "fe80::5", "192.0.2.130", "192.0.2.161", "192.0.2.170"):
        assert admin.get(f"/api/ipam/address/{address}").json()["seen"] is None, address
    rows = asyncio.run(db_module.get_seen_addresses(CLOUD_SUBNET))
    assert [row["ip_address"] for row in rows] == ["192.0.2.129", "192.0.2.133", "192.0.2.140", "192.0.2.150"]


def test_cloud_resources_stay_out_of_a_named_vrf_and_a_scoped_view(admin, live, cloud):
    blue = admin.get(f"/api/ipam/subnets/{SUBNET}", params={"vrf": "blue"}).json()
    assert [row["ip_address"] for row in blue["allocations"]] == ["192.0.2.50"]
    assert "192.0.2.10" in blue["available_preview"]
    assert admin.get("/api/ipam/address/192.0.2.129?vrf=blue").json()["seen"] is None
    reader = user_client(admin, "live-reader-cloud", features=["ipam", "mac-tracking"], read_groups=[live["core"]])
    _, subnets = _overview(reader)
    assert subnets[(SUBNET, "")]["seen_address_count"] == 5 and (CLOUD_SUBNET, "") not in subnets
    detail = reader.get(f"/api/ipam/subnets/{SUBNET}").json()
    assert "192.0.2.10" not in {row["ip_address"] for row in detail["allocations"]}
    assert all("cloud" not in row["seen_via"] and row["cloud"] is None for row in detail["allocations"])
    assert reader.get("/api/ipam/address/192.0.2.129").json()["seen"] is None


def test_next_ip_skips_an_address_a_cloud_resource_holds(admin, live, cloud):
    assert admin.get(f"/api/ipam/subnets/{SUBNET}").json()["available_preview"][:3] == [
        "192.0.2.2",
        "192.0.2.3",
        "192.0.2.5",
    ]
    assert "192.0.2.10" not in admin.get(f"/api/ipam/subnets/{SUBNET}").json()["available_preview"]
    # .129 is web-01's; old-01's .130 is free again.
    assert asyncio.run(db_module.allocate_next_ip(subnet=CLOUD_SUBNET))["address"] == "192.0.2.130"


def test_snapshots_count_cloud_addresses_as_used(admin, live, cloud):
    row = asyncio.run(db_module.snapshot_subnet_utilization(SUBNET))
    # The eight of test_snapshots_count_seen_addresses_as_used and .10, .129,
    # .133, .140 and .150.
    assert row is not None and (row["used"], row["reserved"]) == (8 + 5, 9)
    assert asyncio.run(db_module.snapshot_subnet_utilization(CLOUD_SUBNET))["used"] == 4
    # VRF blue: the allocation .30 (no VRF) and blue's .50; no cloud resource.
    assert asyncio.run(db_module.snapshot_subnet_utilization(SUBNET, "blue"))["used"] == 2
    one_pass = {(r["subnet"], r["vrf_name"]): r for r in asyncio.run(db_module.capture_subnet_utilization())}
    assert one_pass[(CLOUD_SUBNET, "")]["used"] == 4 and one_pass[(SUBNET, "")]["used"] == 8 + 5
    assert one_pass[(V6_SUBNET, "")]["used"] == 2


# The bundled demo account of each cloud: an address of one of its instances
# or VMs (an AWS instance's second interface), its subnet and its holder.
_SAMPLE_HOLDERS = [
    ("aws", "10.210.0.11", "10.210.0.0/24", ("instance", "ftdv-ravpn-1", SAMPLE_AWS_NAME)),
    ("azure", "10.231.10.21", "10.231.10.0/24", ("vm", "app-vm-1", SAMPLE_AZURE_NAME)),
    ("gcp", "10.241.10.21", "10.241.10.0/24", ("instance", "app-1", SAMPLE_GCP_NAME)),
]


@pytest.mark.parametrize(("provider", "address", "subnet", "holder"), _SAMPLE_HOLDERS)
def test_a_sample_cloud_accounts_addresses_are_seen(admin, provider, address, subnet, holder):
    assert admin.post(f"/api/sources/sample?provider={provider}").status_code == 201
    resource_type, name, account = holder
    seen = admin.get(f"/api/ipam/address/{address}").json()["seen"]
    assert seen["seen_via"] == ["cloud"] and seen["last_seen"]
    assert seen["cloud"] == {
        "provider": provider,
        "resource_type": resource_type,
        "name": name,
        "account_name": account,
    }
    _, subnets = _overview(admin)
    row = subnets[(subnet, "")]
    assert row["seen_address_count"] == row["unrecorded_address_count"] >= 1
    detail = admin.get(f"/api/ipam/subnets/{subnet}").json()
    found = next(r for r in detail["allocations"] if r["ip_address"] == address)
    assert (found["source_type"], found["hostname"], found["cloud"]["name"]) == ("seen", name, name)


_SAMPLES = {"aws": build_aws_sample, "azure": build_azure_sample, "gcp": build_gcp_sample}


def _values_under(value: Any, keys: tuple[str, ...]) -> list[str]:
    """Every text stored under one of ``keys`` anywhere in ``value``."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in keys:
                found.extend(str(v) for v in (item if isinstance(item, list) else [item]) if v)
            else:
                found.extend(_values_under(item, keys))
    elif isinstance(value, list):
        for item in value:
            found.extend(_values_under(item, keys))
    return found


@pytest.mark.parametrize(
    ("provider", "held_too", "never"),
    [
        # A NAT gateway, a load balancer's interface, a Redshift endpoint; a
        # customer gateway's on-premises address.
        ("aws", {"10.200.10.5", "10.200.10.80", "10.200.20.50"}, {"198.51.100.10"}),
        # An Azure Firewall, a load balancer frontend, a private endpoint; an
        # on-premises BGP peer.
        ("azure", {"10.230.1.4", "10.231.10.100", "10.231.20.40"}, {"10.10.0.1", "198.51.100.20"}),
        # An internal load balancer, a Private Service Connect endpoint, Cloud
        # SQL; a Cloud Router's link-local address, a subnet's gateway, an
        # alias range.
        ("gcp", {"10.241.20.100", "10.240.1.50", "10.241.200.3"}, {"169.254.0.1", "10.240.1.1", "10.241.128.17"}),
    ],
)
def test_the_cloud_address_extractor_reads_each_sample(provider, held_too, never):
    resources, _connections = _SAMPLES[provider]()
    held: set[str] = set()
    for resource in resources:
        held.update(str(a) for a in held_addresses(resource["resource_type"], resource.get("metadata")))
    # Every instance or VM: its primary address and each interface's.
    compute = [r for r in resources if r["resource_type"] in ("instance", "vm")]
    assert compute
    for resource in compute:
        wanted = set(_values_under(resource["metadata"], ("private_ip", "private_ips")))
        assert wanted and wanted <= held, resource["name"]
    assert held_too <= held and not never & held
    # Never a public address (an AWS, Azure or GCP one, of any resource).
    public = set(_values_under([r.get("metadata") for r in resources], ("public_ip", "public_ips")))
    assert public and not public & held
    assert not any(ipaddress.ip_address(a).is_link_local for a in held)
    # Every resource type that keeps a private address is one the query reads.
    for resource in resources:
        if _values_under(resource.get("metadata"), ("private_ip", "private_ips", "ip_addresses")):
            assert resource["resource_type"] in ADDRESS_HOLDER_TYPES, resource["resource_type"]


def test_a_network_interface_of_its_own_holds_its_private_addresses():
    found = held_addresses(
        "network_interface",
        {
            "mac": "00-00-5E-00-53-E1",
            "private_ips": ["192.0.2.9", "2001:db8::9", "fe80::9", "192.0.2.16/28", "not an address"],
            "public_ips": ["203.0.113.9"],
        },
    )
    assert found == {
        ipaddress.ip_address("192.0.2.9"): "00:00:5e:00:53:e1",
        ipaddress.ip_address("2001:db8::9"): "00:00:5e:00:53:e1",
    }
    # An instance's primary address takes its interface's MAC.
    assert held_addresses(
        "INSTANCE", {"private_ip": "192.0.2.9", "interfaces": [{"mac": _mac("e2"), "private_ips": ["192.0.2.9"]}]}
    ) == {ipaddress.ip_address("192.0.2.9"): _mac("e2")}
    # A type that holds no address, or no metadata: nothing.
    assert held_addresses("subnet", {"private_ip": "192.0.2.9"}) == {}
    assert held_addresses("vm", None) == {}
