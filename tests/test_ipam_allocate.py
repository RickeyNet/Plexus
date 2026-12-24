"""Tests for IPAM-driven provisioning (Phase H) - allocate_next_ip + lifecycle."""

from __future__ import annotations

import asyncio
import contextvars
import time

import pytest
import routes.database as db_module
from netcontrol.routes import monitoring, state

from mcp_helpers import admin_client, user_client


@pytest.fixture
def alloc_db(monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-ipam-allocate")

    async def _prepare():
        await db_module.init_db()

    asyncio.run(_prepare())


async def _seed_host(group: str, hostname: str, ip: str, vrf: str = "") -> None:
    db = await db_module.get_db()
    try:
        cur = await db.execute("INSERT OR IGNORE INTO inventory_groups (name) VALUES (?)", (group,))
        if cur.lastrowid:
            gid = int(cur.lastrowid)
        else:
            cur2 = await db.execute("SELECT id FROM inventory_groups WHERE name = ?", (group,))
            row = await cur2.fetchone()
            gid = int(row[0])
        await db.execute(
            "INSERT INTO hosts (group_id, hostname, ip_address, vrf_name, status) VALUES (?, ?, ?, ?, ?)",
            (gid, hostname, ip, vrf, "online"),
        )
        await db.commit()
    finally:
        await db.close()


def test_allocate_next_ip_skips_inventory_hosts(alloc_db):
    async def _go():
        await _seed_host("G1", "h1", "10.0.0.1")
        await _seed_host("G1", "h2", "10.0.0.2")
        result = await db_module.allocate_next_ip(subnet="10.0.0.0/29", hostname="new-device")
        assert result["address"] == "10.0.0.3"
        assert result["state"] == "pending"
        assert result["subnet"] == "10.0.0.0/29"
        assert result["id"] > 0

    asyncio.run(_go())


def test_allocate_concurrent_calls_dont_collide(alloc_db):
    async def _go():
        a = await db_module.allocate_next_ip(subnet="192.168.1.0/30")
        b = await db_module.allocate_next_ip(subnet="192.168.1.0/30")
        # /30 has two usable hosts: .1 and .2
        assert a["address"] == "192.168.1.1"
        assert b["address"] == "192.168.1.2"
        # Third should fail - no addresses left
        with pytest.raises(ValueError, match="No available"):
            await db_module.allocate_next_ip(subnet="192.168.1.0/30")

    asyncio.run(_go())


def test_allocate_respects_existing_reservations(alloc_db):
    async def _go():
        # Reserve .1–.3
        await db_module.create_ipam_reservation(
            "10.10.0.0/29",
            start_ip="10.10.0.1",
            end_ip="10.10.0.3",
            reason="lab gear",
            created_by="tester",
        )
        result = await db_module.allocate_next_ip(subnet="10.10.0.0/29")
        assert result["address"] == "10.10.0.4"

    asyncio.run(_go())


def test_allocate_vrf_isolation(alloc_db):
    async def _go():
        await _seed_host("Tenant-A", "ha", "172.16.0.1", vrf="tenant-a")
        # Same address occupied in tenant-a should not block allocation in tenant-b
        result = await db_module.allocate_next_ip(subnet="172.16.0.0/29", vrf_name="tenant-b")
        assert result["address"] == "172.16.0.1"
        assert result["vrf_name"] == "tenant-b"

    asyncio.run(_go())


# Older than the window an address counts as seen live (SEEN_WINDOW_DAYS).
STALE = "2000-01-01 00:00:00"


async def _seed_sightings(arp: list[tuple[str, str, bool]], leases: list[tuple[str, str]]) -> None:
    """ARP rows (address, vrf, stale) read by one invented switch, and DHCP
    leases (address, state) of one invented DHCP server, reported now."""
    db = await db_module.get_db()
    try:
        cursor = await db.execute("INSERT INTO inventory_groups (name) VALUES ('Switches') RETURNING id")
        group_id = int((await cursor.fetchone())[0])
        cursor = await db.execute(
            "INSERT INTO hosts (group_id, hostname, ip_address, status) VALUES (?, 'sw-lab', '198.51.100.10', "
            "'online') RETURNING id",
            (group_id,),
        )
        host_id = int((await cursor.fetchone())[0])
        for index, (address, vrf, stale) in enumerate(arp, start=1):
            mac = f"00:00:5e:00:53:{index:02x}"
            if stale:
                await db.execute(
                    "INSERT INTO arp_table (host_id, ip_address, mac_address, vrf, last_seen) VALUES (?, ?, ?, ?, ?)",
                    (host_id, address, mac, vrf, STALE),
                )
            else:
                await db.execute(
                    "INSERT INTO arp_table (host_id, ip_address, mac_address, vrf) VALUES (?, ?, ?, ?)",
                    (host_id, address, mac, vrf),
                )
        if leases:
            cursor = await db.execute(
                "INSERT INTO dhcp_servers (provider, name) VALUES ('opnsense', 'dhcp-lab') RETURNING id"
            )
            server_id = int((await cursor.fetchone())[0])
            for index, (address, lease_state) in enumerate(leases, start=1):
                await db.execute(
                    "INSERT INTO dhcp_leases (server_id, address, mac_address, state) VALUES (?, ?, ?, ?)",
                    (server_id, address, f"00:00:5e:00:53:{0x80 + index:02x}", lease_state),
                )
        await db.commit()
    finally:
        await db.close()


def test_allocate_skips_addresses_seen_live(alloc_db):
    async def _go():
        # .1 answers ARP now, .2 only did long ago, .3 holds a DHCP lease.
        await _seed_sightings([("192.0.2.1", "", False), ("192.0.2.2", "", True)], [("192.0.2.3", "active")])
        first = await db_module.allocate_next_ip(subnet="192.0.2.0/29")
        second = await db_module.allocate_next_ip(subnet="192.0.2.0/29")
        assert first["address"] == "192.0.2.2"
        assert second["address"] == "192.0.2.4"

    asyncio.run(_go())


def test_allocate_skips_device_interface_addresses(alloc_db):
    async def _go():
        # A router's interface holds .1 in the global table and .2 in tenant-a; no host,
        # allocation or sighting records either.
        await _seed_host("G1", "edge-rtr", "198.51.100.9")
        db = await db_module.get_db()
        try:
            cur = await db.execute("SELECT id FROM hosts WHERE hostname = 'edge-rtr'")
            host_id = int((await cur.fetchone())[0])
            await db.executemany(
                """INSERT INTO interface_addresses
                   (host_id, interface, interface_key, address, prefix_length, network, vrf_name, role,
                    protocol, svi_vid, collected_at)
                   VALUES (?, ?, ?, ?, 29, '192.0.2.0/29', ?, 'primary', 'ipv4', 0, '2026-01-01T00:00:00')""",
                [
                    (host_id, "Gi0/0/1", "gi0/0/1", "192.0.2.1", ""),
                    (host_id, "Gi0/0/2", "gi0/0/2", "192.0.2.2", "tenant-a"),
                ],
            )
            await db.commit()
        finally:
            await db.close()
        # Each VRF passes over its own interface address; with no VRF named, over both.
        preview = (await db_module.get_ipam_subnet_detail("192.0.2.0/29", vrf="tenant-a"))["available_preview"]
        assert preview[:2] == ["192.0.2.1", "192.0.2.3"]
        in_a = await db_module.allocate_next_ip(subnet="192.0.2.0/29", vrf_name="tenant-a")
        in_any = await db_module.allocate_next_ip(subnet="192.0.2.0/29")
        assert in_a["address"] == "192.0.2.1"
        assert in_any["address"] == "192.0.2.3"

    asyncio.run(_go())


def test_a_device_interface_address_is_not_counted_available(alloc_db):
    async def _go():
        # A router's interfaces hold .1 in the global table and .2 in tenant-a; no host,
        # allocation or sighting records either. The reserved .6 is an interface address too.
        await _seed_host("G1", "edge-rtr", "198.51.100.9")
        db = await db_module.get_db()
        try:
            cur = await db.execute("SELECT id FROM hosts WHERE hostname = 'edge-rtr'")
            host_id = int((await cur.fetchone())[0])
            await db.executemany(
                """INSERT INTO interface_addresses
                   (host_id, interface, interface_key, address, prefix_length, network, vrf_name, role,
                    protocol, svi_vid, collected_at)
                   VALUES (?, ?, ?, ?, 29, '192.0.2.0/29', ?, 'primary', 'ipv4', 0, '2026-01-01T00:00:00')""",
                [
                    (host_id, "Gi0/0/1", "gi0/0/1", "192.0.2.1", ""),
                    (host_id, "Gi0/0/3", "gi0/0/3", "192.0.2.6", ""),
                    (host_id, "Gi0/0/2", "gi0/0/2", "192.0.2.2", "tenant-a"),
                ],
            )
            await db.commit()
        finally:
            await db.close()
        await db_module.create_ipam_reservation(subnet="192.0.2.0/29", start_ip="192.0.2.6", end_ip="192.0.2.6")

        def counts(row: dict) -> tuple[int, int, int]:
            return row["in_use_address_count"], row["reserved_address_count"], row["available_address_count"]

        # Six usable addresses, one reserved; the reserved interface address is in use, counted once.
        for vrf, in_use, available in (("", 2, 4), ("tenant-a", 1, 4), (None, 3, 3)):
            detail = await db_module.get_ipam_subnet_detail("192.0.2.0/29", vrf=vrf)
            assert counts(detail["summary"]) == (in_use, 1, available), vrf
        # A caller whose scope leaves the router out counts them too, as next-IP does for it.
        scoped = await db_module.get_ipam_subnet_detail("192.0.2.0/29", vrf="", group_ids=[])
        assert counts(scoped["summary"]) == (2, 1, 4)

        for group_ids in (None, []):
            overview = await db_module.get_ipam_overview(group_ids=group_ids)
            rows = {(s["subnet"], s["vrf_name"]): s for s in overview["subnets"]}
            if group_ids is None:
                assert counts(rows[("192.0.2.0/29", "")]) == (2, 1, 4)
                assert counts(rows[("192.0.2.0/29", "tenant-a")]) == (1, 1, 4)
            else:
                # Out of scope the subnet is not listed, so nothing of it is counted.
                assert ("192.0.2.0/29", "") not in rows

    asyncio.run(_go())


def test_allocate_in_a_vrf_skips_only_that_vrfs_sightings(alloc_db):
    async def _go():
        # An ARP row of tenant-a, and a lease (global table: it has no VRF).
        await _seed_sightings([("192.0.2.1", "tenant-a", False)], [("192.0.2.2", "active")])
        in_a = await db_module.allocate_next_ip(subnet="192.0.2.0/29", vrf_name="tenant-a")
        in_b = await db_module.allocate_next_ip(subnet="192.0.2.0/29", vrf_name="tenant-b")
        assert in_a["address"] == "192.0.2.2"
        assert in_b["address"] == "192.0.2.1"

    asyncio.run(_go())


def test_release_frees_ip_for_re_allocation(alloc_db):
    async def _go():
        first = await db_module.allocate_next_ip(subnet="10.20.0.0/30")
        assert first["address"] == "10.20.0.1"

        # Mark released
        await db_module.update_pending_allocation_state(first["id"], state="released")

        # Now .1 should be available again
        second = await db_module.allocate_next_ip(subnet="10.20.0.0/30")
        assert second["address"] == "10.20.0.1"
        assert second["id"] != first["id"]

    asyncio.run(_go())


def test_expire_stale_pending_allocations(alloc_db):
    async def _go():
        # Allocate with TTL of 60s (will not expire on its own)
        result = await db_module.allocate_next_ip(subnet="10.30.0.0/30", ttl_seconds=60)
        # Manually backdate expires_at to the past
        db = await db_module.get_db()
        try:
            await db.execute(
                "UPDATE ipam_pending_allocations SET expires_at = '2000-01-01T00:00:00' WHERE id = ?",
                (result["id"],),
            )
            await db.commit()
        finally:
            await db.close()

        expired = await db_module.expire_stale_pending_allocations()
        assert expired == 1

        refreshed = await db_module.get_pending_allocation(result["id"])
        assert refreshed["state"] == "released"

        # Address is free again
        new = await db_module.allocate_next_ip(subnet="10.30.0.0/30")
        assert new["address"] == "10.30.0.1"

    asyncio.run(_go())


def test_invalid_subnet_raises(alloc_db):
    async def _go():
        with pytest.raises(ValueError, match="Invalid subnet"):
            await db_module.allocate_next_ip(subnet="not-a-cidr")

    asyncio.run(_go())


def test_list_pending_allocations_filters_by_state(alloc_db):
    async def _go():
        a = await db_module.allocate_next_ip(subnet="10.40.0.0/29")
        b = await db_module.allocate_next_ip(subnet="10.40.0.0/29")
        await db_module.update_pending_allocation_state(a["id"], state="released")

        pending_only = await db_module.list_pending_allocations(state="pending")
        pending_ids = {p["id"] for p in pending_only}
        assert b["id"] in pending_ids
        assert a["id"] not in pending_ids

        released_only = await db_module.list_pending_allocations(state="released")
        released_ids = {p["id"] for p in released_only}
        assert a["id"] in released_ids

    asyncio.run(_go())


SUBNET = "192.0.2.0/24"


def _holders(admin, address: str, vrf: str) -> list[tuple[str, bool]]:
    """(host name, still held) of each line of the address history in ``vrf``."""
    resp = admin.get(f"/api/ipam/history/{address}", params={"vrf": vrf})
    assert resp.status_code == 200, resp.text
    return [(h["hostname"], h["ended_at"] is None) for h in resp.json()["history"]]


def test_an_allocation_added_in_a_vrf_is_kept_in_that_vrf(monkeypatch, request):
    """The drill-down's + Add IP Allocation in a VRF: the allocation and its
    address history are in that VRF, and an address may be allocated once
    per VRF."""
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    url = f"/api/ipam/subnets/{SUBNET}/allocations"
    blue = admin.post(url, json={"address": "192.0.2.30", "hostname": "nas-blue", "vrf_name": " blue "})
    assert blue.status_code == 201, blue.text
    blue_row = blue.json()["allocation"]
    assert blue_row["vrf_name"] == "blue"
    # The same address in the global table is a second allocation.
    plain = admin.post(url, json={"address": "192.0.2.30", "hostname": "nas-01"})
    assert plain.status_code == 201, plain.text
    assert plain.json()["allocation"]["vrf_name"] == "" and plain.json()["allocation"]["id"] != blue_row["id"]
    assert _holders(admin, "192.0.2.30", "blue") == [("nas-blue", True)]
    assert _holders(admin, "192.0.2.30", "") == [("nas-01", True)]
    # A VRF named here gets a VRF record, as a subnet defined in one does.
    assert "blue" in {v["name"] for v in admin.get("/api/ipam/vrfs").json()["vrfs"]}

    # Each VRF's drill-down lists its own.
    for vrf, hostname in (("blue", "nas-blue"), ("", "nas-01")):
        detail = admin.get(f"/api/ipam/subnets/{SUBNET}", params={"vrf": vrf}).json()
        assert [(a["ip_address"], a["hostname"], a["vrf_name"]) for a in detail["allocations"]] == [
            ("192.0.2.30", hostname, vrf)
        ]

    # Removing blue's ends its history in blue only.
    assert admin.delete(f"/api/ipam/allocations/{blue_row['id']}").status_code == 200
    assert _holders(admin, "192.0.2.30", "blue") == [("nas-blue", False)]
    assert _holders(admin, "192.0.2.30", "") == [("nas-01", True)]

    # As long a VRF name as the drill-down's vrf takes, no longer.
    assert admin.post(url, json={"address": "192.0.2.31", "vrf_name": "v" * 201}).status_code == 422

    # As long a host name as the CSV import's dns_name takes, no longer; so
    # does the next free address.
    assert admin.post(url, json={"address": "192.0.2.31", "hostname": "h" * 256}).status_code == 422
    held = admin.post("/api/ipam/allocate", json={"subnet": SUBNET, "hostname": "h" * 256})
    assert held.status_code == 422, held.text
    longest = admin.post(url, json={"address": "192.0.2.31", "hostname": "h" * 255})
    assert longest.status_code == 201, longest.text
    assert longest.json()["allocation"]["dns_name"] == "h" * 255


def test_a_committed_next_address_keeps_its_vrf(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    resp = admin.post("/api/ipam/allocate", json={"subnet": "198.51.100.0/29", "vrf_name": "blue", "hostname": "app-b"})
    assert resp.status_code == 201, resp.text
    pending = resp.json()["allocation"]
    resp = admin.post(f"/api/ipam/allocate/{pending['id']}/commit")
    assert resp.status_code == 200, resp.text
    assert resp.json()["ipam_allocation"]["vrf_name"] == "blue"
    assert _holders(admin, pending["address"], "blue") == [("app-b", True)]
    assert _holders(admin, pending["address"], "") == []


def test_a_second_allocation_of_an_address_in_one_vrf_is_refused(monkeypatch, request):
    """An address is allocated once per VRF: a second POST answers 409,
    whatever the address's spelling, and the first allocation stays."""
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    url = f"/api/ipam/subnets/{SUBNET}/allocations"
    assert admin.post(url, json={"address": "192.0.2.40", "hostname": "printer-01"}).status_code == 201
    again = admin.post(url, json={"address": "192.0.2.40", "hostname": "printer-02"})
    assert again.status_code == 409, again.text
    assert "192.0.2.40 is already allocated in the global table" in again.text
    assert admin.post(url, json={"address": "192.0.2.40", "vrf_name": "blue"}).status_code == 201
    blue_again = admin.post(url, json={"address": "192.0.2.40", "vrf_name": "blue"})
    assert blue_again.status_code == 409 and "in VRF blue" in blue_again.text
    assert _holders(admin, "192.0.2.40", "") == [("printer-01", True)]

    # The canonical text is stored, so another spelling is the same address.
    v6_url = "/api/ipam/subnets/2001:db8:0:1::/64/allocations"
    first = admin.post(v6_url, json={"address": "2001:DB8:0:1::0A", "hostname": "nas-v6"})
    assert first.status_code == 201, first.text
    assert first.json()["allocation"]["address"] == "2001:db8:0:1::a"
    assert admin.post(v6_url, json={"address": "2001:db8:0:1::a"}).status_code == 409


def test_committing_an_address_allocated_meanwhile_is_refused(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    resp = admin.post("/api/ipam/allocate", json={"subnet": "198.51.100.8/29", "hostname": "app-c"})
    assert resp.status_code == 201, resp.text
    pending = resp.json()["allocation"]
    # Recorded by hand before the commit.
    manual = admin.post(
        "/api/ipam/subnets/198.51.100.8/29/allocations", json={"address": pending["address"], "hostname": "manual"}
    )
    assert manual.status_code == 201, manual.text
    refused = admin.post(f"/api/ipam/allocate/{pending['id']}/commit")
    assert refused.status_code == 409, refused.text
    assert asyncio.run(db_module.get_pending_allocation(pending["id"]))["state"] == "pending"
    assert _holders(admin, pending["address"], "") == [("manual", True)]


async def _backdate_hold(allocation_id: int) -> None:
    db = await db_module.get_db()
    try:
        await db.execute(
            "UPDATE ipam_pending_allocations SET expires_at = '2000-01-01T00:00:00' WHERE id = ?", (allocation_id,)
        )
        await db.commit()
    finally:
        await db.close()


def test_committing_an_expired_hold_is_refused(monkeypatch, request):
    """409 before and after the retention pass closes the hold, and nothing
    is allocated."""
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    resp = admin.post("/api/ipam/allocate", json={"subnet": "198.51.100.16/29", "hostname": "app-d"})
    assert resp.status_code == 201, resp.text
    pending = resp.json()["allocation"]
    asyncio.run(_backdate_hold(pending["id"]))

    def commit_refused() -> None:
        refused = admin.post(f"/api/ipam/allocate/{pending['id']}/commit")
        assert refused.status_code == 409, refused.text
        assert f"The hold on {pending['address']} ran out" in refused.text
        assert _holders(admin, pending["address"], "") == []

    commit_refused()
    assert asyncio.run(db_module.get_pending_allocation(pending["id"]))["state"] == "pending"
    assert asyncio.run(monitoring.run_retention_cleanup()) == []
    assert asyncio.run(db_module.get_pending_allocation(pending["id"]))["state"] == "released"
    commit_refused()


def test_committing_a_hold_given_back_in_time_says_released(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    resp = admin.post("/api/ipam/allocate", json={"subnet": "198.51.100.24/29"})
    assert resp.status_code == 201, resp.text
    pending = resp.json()["allocation"]
    assert admin.post(f"/api/ipam/allocate/{pending['id']}/release").status_code == 200
    refused = admin.post(f"/api/ipam/allocate/{pending['id']}/commit")
    assert refused.status_code == 409 and "already released" in refused.text


def test_the_retention_pass_closes_expired_holds_only(alloc_db):
    async def _go():
        old = await db_module.allocate_next_ip(subnet="203.0.113.8/29")
        live = await db_module.allocate_next_ip(subnet="203.0.113.8/29")
        await _backdate_hold(old["id"])
        assert await monitoring.run_retention_cleanup() == []
        assert (await db_module.get_pending_allocation(old["id"]))["state"] == "released"
        assert (await db_module.get_pending_allocation(live["id"]))["state"] == "pending"

    asyncio.run(_go())


def test_a_failed_hold_cleanup_does_not_stop_the_retention_pass(alloc_db, monkeypatch):
    ran: list[str] = []

    async def broken():
        raise RuntimeError("table locked")

    async def later(*_args, **_kwargs):
        ran.append("tls_certificates")

    monkeypatch.setattr(db_module, "expire_stale_pending_allocations", broken)
    monkeypatch.setattr(db_module, "purge_tls_certificates", later)
    assert asyncio.run(monitoring.run_retention_cleanup()) == ["ip_holds"]
    assert ran == ["tls_certificates"]


def test_the_drill_down_preview_skips_addresses_next_ip_holds(monkeypatch, request):
    """An address next-IP handed out and nobody committed yet is not offered
    as free in the drill-down of its VRF, until the hold expires."""
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    subnet = "203.0.113.0/29"

    def allocate(vrf: str) -> dict:
        resp = admin.post("/api/ipam/allocate", json={"subnet": subnet, "vrf_name": vrf})
        assert resp.status_code == 201, resp.text
        return resp.json()["allocation"]

    def preview(vrf: str) -> list[str]:
        resp = admin.get(f"/api/ipam/subnets/{subnet}", params={"vrf": vrf})
        assert resp.status_code == 200, resp.text
        return resp.json()["available_preview"]

    held = allocate("")
    assert [allocate("blue")["address"], allocate("blue")["address"]] == ["203.0.113.1", "203.0.113.2"]
    assert held["address"] == "203.0.113.1"
    # Each VRF's holds only: blue's .2 is free in the global table.
    assert preview("") == ["203.0.113.2", "203.0.113.3", "203.0.113.4", "203.0.113.5", "203.0.113.6"]
    assert preview("blue") == ["203.0.113.3", "203.0.113.4", "203.0.113.5", "203.0.113.6"]

    async def expire() -> None:
        db = await db_module.get_db()
        try:
            await db.execute(
                "UPDATE ipam_pending_allocations SET expires_at = '2000-01-01T00:00:00' WHERE id = ?", (held["id"],)
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(expire())
    assert preview("")[0] == "203.0.113.1"


def test_allocate_next_ip_at_once_gives_distinct_addresses(alloc_db):
    async def _go():
        results = await asyncio.gather(
            *(db_module.allocate_next_ip(subnet="198.51.100.0/24", vrf_name="tenant-a") for _ in range(30))
        )
        addresses = [r["address"] for r in results]
        assert len(set(addresses)) == len(addresses), sorted(addresses)

    asyncio.run(_go())


def test_allocate_next_ip_at_once_fills_the_subnet_once(alloc_db):
    """More requests than addresses: each address goes out once and the rest
    are refused, so a refusal gives up its turn too."""

    async def _go():
        results = await asyncio.wait_for(
            asyncio.gather(
                *(db_module.allocate_next_ip(subnet="203.0.113.0/29") for _ in range(10)),
                return_exceptions=True,
            ),
            timeout=30,
        )
        addresses = sorted(r["address"] for r in results if isinstance(r, dict))
        assert addresses == [f"203.0.113.{n}" for n in range(1, 7)]
        assert sum(isinstance(r, ValueError) for r in results) == 4

    asyncio.run(_go())


def test_next_ip_skips_a_hold_committed_while_it_reads(alloc_db, monkeypatch):
    """A hold another request commits between next-IP's reads of the holds
    and of the allocations (the allocation is saved, then the hold closed)
    still takes its address."""

    async def _go():
        held = await db_module.allocate_next_ip(subnet="203.0.113.16/29")
        source = await db_module.get_or_create_builtin_ipam_source()

        async def _commit_hold():
            assert await db_module.create_local_ipam_allocation(
                source_id=int(source["id"]), subnet=held["subnet"], address=held["address"], return_existing=False
            )
            await db_module.update_pending_allocation_state(held["id"], state="committed")

        conn_type = db_module._PostgresConnectionCompat
        real_execute = conn_type.execute
        commits: list[asyncio.Task] = []

        async def _execute(self, query, params=()):
            result = await real_execute(self, query, params)
            reads = "FROM ipam_pending_allocations" in query or "FROM ipam_allocations" in query
            if reads and not commits and query.lstrip().startswith("SELECT"):
                # After the first of the two reads, on a connection of its own.
                commits.append(asyncio.create_task(_commit_hold(), context=contextvars.Context()))
                await commits[0]
            return result

        monkeypatch.setattr(conn_type, "execute", _execute)
        second = await db_module.allocate_next_ip(subnet="203.0.113.16/29")
        assert commits
        assert held["address"] == "203.0.113.17" and second["address"] == "203.0.113.18"

    asyncio.run(_go())


async def _seed_scopes(*ranges: tuple[str, str], enabled: bool = True, name: str = "dhcp-branch") -> None:
    server = await db_module.create_dhcp_server("kea", name, enabled=enabled)
    scopes = [
        {"external_id": str(n), "subnet": "192.0.2.0/24", "range_start": start, "range_end": end}
        for n, (start, end) in enumerate(ranges)
    ]
    await db_module.replace_dhcp_server_snapshot(server["id"], scopes, [])


async def _next(subnet: str, vrf: str = "") -> str:
    return (await db_module.allocate_next_ip(subnet=subnet, vrf_name=vrf))["address"]


async def _preview(subnet: str, vrf: str | None = None) -> list[str]:
    return (await db_module.get_ipam_subnet_detail(subnet, vrf=vrf))["available_preview"]


DHCP_ONLY = "the only free ones are in a DHCP server's dynamic range"


def test_next_ip_skips_every_pool_of_a_kea_subnet(alloc_db):
    """A Kea subnet with a range pool and a CIDR pool, synced as the adapter
    reads it: next-IP hands out no address of either."""
    from netcontrol.routes.dhcp_adapters import collect_dhcp_snapshot

    subnet4 = [
        {"id": 1, "subnet": "192.0.2.0/28", "pools": [{"pool": "192.0.2.1 - 192.0.2.4"}, {"pool": "192.0.2.8/30"}]}
    ]

    async def _fake_fetch(url, *, json_body=None, **_kwargs):
        if (json_body or {}).get("command") == "config-get":
            return [{"result": 0, "arguments": {"Dhcp4": {"subnet4": subnet4}}}]
        return [{"result": 0, "arguments": {"leases": []}}]

    async def _go():
        server = await db_module.create_dhcp_server("kea", "dhcp-pools")
        kea = {"provider": "kea", "base_url": "http://dhcp.example.com/", "auth_type": "none", "verify_tls": 1}
        snapshot = await collect_dhcp_snapshot(kea, {}, fetch_json=_fake_fetch)
        await db_module.replace_dhcp_server_snapshot(server["id"], snapshot["scopes"], snapshot["leases"])
        assert len(await db_module.list_dhcp_scopes(server_id=server["id"])) == 2
        assert [await _next("192.0.2.0/28") for _ in range(6)] == [f"192.0.2.{n}" for n in (5, 6, 7, 12, 13, 14)]
        with pytest.raises(ValueError, match=DHCP_ONLY):
            await _next("192.0.2.0/28")

    asyncio.run(_go())


def test_next_ip_and_preview_skip_dhcp_ranges(alloc_db):
    async def _go():
        # Two overlapping ranges, and one that starts below the subnet.
        await _seed_scopes(("192.0.2.2", "192.0.2.3"), ("192.0.2.3", "192.0.2.4"), ("192.0.1.200", "192.0.2.0"))
        assert await _preview("192.0.2.0/29") == ["192.0.2.1", "192.0.2.5", "192.0.2.6"]
        assert await _preview("192.0.2.0/29", "") == ["192.0.2.1", "192.0.2.5", "192.0.2.6"]
        assert [await _next("192.0.2.0/29") for _ in range(3)] == ["192.0.2.1", "192.0.2.5", "192.0.2.6"]
        with pytest.raises(ValueError, match=DHCP_ONLY):
            await _next("192.0.2.0/29")

    asyncio.run(_go())


def test_a_dhcp_range_does_not_apply_in_a_named_vrf(alloc_db):
    async def _go():
        await _seed_scopes(("192.0.2.1", "192.0.2.6"))
        assert await _preview("192.0.2.0/29", "blue") == [f"192.0.2.{n}" for n in range(1, 7)]
        assert await _next("192.0.2.0/29", "blue") == "192.0.2.1"
        assert await _preview("192.0.2.0/29", "") == []

    asyncio.run(_go())


def test_a_disabled_dhcp_server_takes_no_addresses(alloc_db):
    async def _go():
        await _seed_scopes(("192.0.2.1", "192.0.2.6"), enabled=False)
        assert (await _preview("192.0.2.0/29"))[0] == "192.0.2.1"
        assert await _next("192.0.2.0/29") == "192.0.2.1"

    asyncio.run(_go())


def test_a_blank_or_invalid_dhcp_range_is_ignored(alloc_db):
    async def _go():
        await _seed_scopes(
            ("", ""),
            ("192.0.2.1", ""),
            ("", "192.0.2.6"),
            ("pool-a", "192.0.2.6"),
            ("192.0.2.6", "192.0.2.1"),
            ("192.0.2.1", "2001:db8::6"),
        )
        assert await _preview("192.0.2.0/29") == [f"192.0.2.{n}" for n in range(1, 7)]
        assert await _next("192.0.2.0/29") == "192.0.2.1"

    asyncio.run(_go())


def test_an_ipv6_dhcp_range_is_stepped_over_whole(alloc_db):
    async def _go():
        # Far too long a range to walk or list address by address.
        await _seed_scopes(("2001:db8::1", "2001:db8::ffff:ffff:ffff"))
        assert (await _preview("2001:db8::/64"))[0] == "2001:db8:0:0:1::"
        assert await _next("2001:db8::/64") == "2001:db8:0:0:1::"
        # IPv4 subnets are untouched by it.
        assert await _next("192.0.2.0/29") == "192.0.2.1"
        with pytest.raises(ValueError, match=DHCP_ONLY):
            await _next("2001:db8::/80")

    asyncio.run(_go())


def test_a_full_subnet_does_not_blame_a_dhcp_range(alloc_db):
    async def _go():
        # The range lies elsewhere, then covers only an address already taken.
        await _seed_scopes(("198.51.100.1", "198.51.100.9"), ("192.0.2.1", "192.0.2.1"))
        await _seed_host("G1", "h1", "192.0.2.1")
        await _seed_host("G1", "h2", "192.0.2.2")
        with pytest.raises(ValueError) as refused:
            await _next("192.0.2.0/30")
        assert str(refused.value) == "No available addresses in 192.0.2.0/30"

    asyncio.run(_go())


def test_the_409_says_when_only_dhcp_addresses_are_left(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    asyncio.run(_seed_scopes(("203.0.113.1", "203.0.113.6")))
    resp = admin.post("/api/ipam/allocate", json={"subnet": "203.0.113.0/29"})
    assert resp.status_code == 409, resp.text
    assert DHCP_ONLY in resp.text


def test_allocate_jumps_past_a_huge_reserved_range(alloc_db):
    async def _go():
        # 2**63 addresses: far too many to walk or list one by one.
        await db_module.create_ipam_reservation("2001:db8::/64", start_ip="2001:db8::1", end_ip="2001:db8::8000:0:0:0")
        started = time.perf_counter()
        address = await _next("2001:db8::/64")
        assert time.perf_counter() - started < 1
        assert address == "2001:db8::8000:0:0:1"

    asyncio.run(_go())


def test_subnet_detail_compares_a_huge_reserved_range(alloc_db):
    async def _go():
        # 2**63 addresses, and a second range inside the first: counted once.
        await db_module.create_ipam_reservation("2001:db8::/64", start_ip="2001:db8::1", end_ip="2001:db8::8000:0:0:0")
        await db_module.create_ipam_reservation("2001:db8::/64", start_ip="2001:db8::5", end_ip="2001:db8::9")
        gid = await db_module.create_group("v6-hosts")
        await db_module.add_host(gid, "held", "2001:db8::2")
        await db_module.add_host(gid, "free", "2001:db8::8000:0:0:2")
        started = time.perf_counter()
        detail = await db_module.get_ipam_subnet_detail("2001:db8::/64")
        assert time.perf_counter() - started < 1
        summary = detail["summary"]
        assert summary["reserved_address_count"] == 2**63
        assert summary["allocated_address_count"] == 1
        # Usable less the reserved range and the one host outside it.
        assert summary["available_address_count"] == summary["usable_address_count"] - 2**63 - 1
        assert {row["ip_address"]: row["is_reserved"] for row in detail["allocations"]} == {
            "2001:db8::2": True,
            "2001:db8::8000:0:0:2": False,
        }
        assert [r["address_count"] for r in detail["reservations"]] == [2**63, 5]
        # The preview starts past the range and passes over the host.
        assert detail["available_preview"][:2] == ["2001:db8::8000:0:0:1", "2001:db8::8000:0:0:3"]

    asyncio.run(_go())


def test_subnet_detail_ignores_a_reserved_range_it_cannot_read(alloc_db):
    async def _go():
        for start, end in (("", ""), ("pool-a", "192.0.2.6"), ("192.0.2.6", "192.0.2.1"), ("192.0.2.1", "2001:db8::6")):
            await db_module.create_ipam_reservation("192.0.2.0/29", start_ip=start, end_ip=end)
        await db_module.create_ipam_reservation("192.0.2.0/29", start_ip="192.0.2.2", end_ip="192.0.2.3")
        detail = await db_module.get_ipam_subnet_detail("192.0.2.0/29")
        assert detail["summary"]["reserved_address_count"] == 2
        assert detail["available_preview"] == ["192.0.2.1", "192.0.2.4", "192.0.2.5", "192.0.2.6"]

    asyncio.run(_go())


def test_allocate_ignores_a_reserved_range_it_cannot_read(alloc_db):
    async def _go():
        # Rows an earlier release could store: blank, reversed, mixed versions.
        for start, end in (("", ""), ("pool-a", "192.0.2.6"), ("192.0.2.6", "192.0.2.1"), ("192.0.2.1", "2001:db8::6")):
            await db_module.create_ipam_reservation("192.0.2.0/29", start_ip=start, end_ip=end)
        assert await _next("192.0.2.0/29") == "192.0.2.1"

    asyncio.run(_go())


PENDING = "/api/ipam/allocate/pending"


def test_the_pending_list_filters_by_subnet_and_vrf_within_object_scope(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)

    def take(subnet: str, vrf: str = "") -> str:
        resp = admin.post("/api/ipam/allocate", json={"subnet": subnet, "vrf_name": vrf})
        assert resp.status_code == 201, resp.text
        return resp.json()["allocation"]["address"]

    def listed(client, **params) -> list[tuple[str, str]]:
        resp = client.get(PENDING, params={"state": "pending", **params})
        assert resp.status_code == 200, resp.text
        return sorted((r["address"], r["vrf_name"]) for r in resp.json()["allocations"])

    # One switch, the gateway of 192.0.2.0/24 in the global table.
    group = admin.post("/api/inventory", json={"name": "lab-core"}).json()["id"]
    host = admin.post(f"/api/inventory/{group}/hosts", json={"hostname": "sw-01", "ip_address": "203.0.113.1"})
    binding = {
        "interface": "Vlan10",
        "interface_key": "vlan10",
        "address": "192.0.2.1",
        "prefix_length": 24,
        "network": SUBNET,
        "vrf_name": "",
        "role": "primary",
        "protocol": "ipv4",
        "svi_vid": 10,
    }
    assert asyncio.run(db_module.replace_host_bindings(host.json()["id"], [binding], {}))

    plain = take(SUBNET)
    blue = take(SUBNET, "blue")
    # Newer than both: a limit applied before the filters would return only it.
    other = take("198.51.100.0/24")

    assert listed(admin) == sorted([(plain, ""), (blue, "blue"), (other, "")])
    assert listed(admin, subnet=SUBNET) == sorted([(plain, ""), (blue, "blue")])
    assert listed(admin, subnet="192.0.2.9/24", vrf="", limit=1) == [(plain, "")]
    assert listed(admin, subnet=SUBNET, vrf="blue", limit=1) == [(blue, "blue")]
    assert listed(admin, vrf="") == sorted([(plain, ""), (other, "")])
    assert admin.get(PENDING, params={"subnet": "not-a-cidr"}).status_code == 400

    reader = user_client(admin, "hold-reader", features=["ipam"], read_groups=[group])
    assert listed(reader) == [(plain, "")]
    assert listed(reader, subnet=SUBNET, vrf="") == [(plain, "")]
    assert listed(reader, subnet=SUBNET, vrf="blue") == []
    assert listed(reader, subnet="198.51.100.0/24") == []

    # A hold that ran out leaves the list, before the retention pass marks it.
    async def _run_out() -> None:
        db = await db_module.get_db()
        try:
            await db.execute(
                "UPDATE ipam_pending_allocations SET expires_at = '2000-01-01T00:00:00' WHERE address = ? AND vrf_name = ''",
                (plain,),
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_run_out())
    assert listed(admin, subnet=SUBNET) == [(blue, "blue")]
