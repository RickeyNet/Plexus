"""Tests for snapshot_subnet_utilization address-space handling.

Regression coverage for the IPv6 OOM/hang: the old code called
``list(net.hosts())`` which materializes 2**64 addresses for an IPv6 /64,
exhausting memory. Utilization is now computed with O(1) integer membership
math, so an IPv6 subnet snapshots instantly. Also verifies /31 (RFC 3021)
reports two usable hosts instead of zero.
"""

from __future__ import annotations

import asyncio

import pytest
import routes.database as db_module


@pytest.fixture
def snap_db(monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-ipam-snapshot")
    asyncio.run(db_module.init_db())


async def _add_host(hostname: str, ip: str) -> None:
    db = await db_module.get_db()
    try:
        cur = await db.execute("INSERT OR IGNORE INTO inventory_groups (name) VALUES ('snap')")
        cur2 = await db.execute("SELECT id FROM inventory_groups WHERE name='snap'")
        gid = int((await cur2.fetchone())[0])
        await db.execute(
            "INSERT INTO hosts (group_id, hostname, ip_address) VALUES (?, ?, ?)",
            (gid, hostname, ip),
        )
        await db.commit()
    finally:
        await db.close()


def test_ipv6_64_snapshot_does_not_enumerate(snap_db):
    """A /64 has 2**64 addresses; this must return quickly, not hang."""

    async def _go():
        await _add_host("v6host", "2001:db8::5")
        # Wall-clock guard: enumeration would never finish; membership math is
        # instant. asyncio.wait_for fails loudly if we regress to enumeration.
        row = await asyncio.wait_for(db_module.snapshot_subnet_utilization("2001:db8::/64"), timeout=10)
        assert row is not None
        assert row["used"] == 1
        # total is clamped to fit SQLite's signed 64-bit INTEGER column.
        assert row["total"] >= 1

    asyncio.run(_go())


def test_ipv6_64_snapshot_stores_a_huge_reserved_range(snap_db):
    """A reserved range of 2**63 addresses or more overflows the count
    column: the stored count is clamped, in one snapshot and in the pass
    over every subnet, and the percent keeps the true share."""
    int64_max = 2**63 - 1

    async def _go():
        subnet = "2001:db8:0:7::/64"
        # 2**63 addresses, then the whole subnet.
        await db_module.create_ipam_reservation(subnet, start_ip="2001:db8:0:7::1", end_ip="2001:db8:0:7:8000::")
        row = await asyncio.wait_for(db_module.snapshot_subnet_utilization(subnet), timeout=10)
        assert row is not None
        assert row["reserved"] == int64_max
        assert row["utilization_pct"] == pytest.approx(50.0)

        await db_module.create_ipam_reservation(
            subnet, start_ip="2001:db8:0:7::", end_ip="2001:db8:0:7:ffff:ffff:ffff:ffff"
        )
        row = await asyncio.wait_for(db_module.snapshot_subnet_utilization(subnet), timeout=10)
        assert (row["total"], row["reserved"], row["free"]) == (int64_max, int64_max, 0)
        assert row["utilization_pct"] == pytest.approx(100.0)

        # A host makes the pass over every subnet take this one in.
        await _add_host("v6reserved", "2001:db8:0:7::5")
        rows = await asyncio.wait_for(db_module.capture_subnet_utilization(), timeout=10)
        stored = [r for r in rows if r["subnet"] == subnet]
        assert [r["reserved"] for r in stored] == [int64_max]

    asyncio.run(_go())


def test_slash31_reports_two_usable_hosts(snap_db):
    async def _go():
        await _add_host("p2p-a", "10.10.0.0")
        await _add_host("p2p-b", "10.10.0.1")
        row = await db_module.snapshot_subnet_utilization("10.10.0.0/31")
        assert row["total"] == 2
        assert row["used"] == 2
        assert row["free"] == 0

    asyncio.run(_go())


def test_slash30_excludes_network_and_broadcast(snap_db):
    async def _go():
        # .0 network, .3 broadcast, .1/.2 usable.
        await _add_host("u1", "10.20.0.1")
        await _add_host("u2", "10.20.0.2")
        await _add_host("net", "10.20.0.0")  # network addr — not usable
        row = await db_module.snapshot_subnet_utilization("10.20.0.0/30")
        assert row["total"] == 2
        assert row["used"] == 2  # network address is not counted

    asyncio.run(_go())


def test_reservations_dedup_against_used(snap_db):
    async def _go():
        await _add_host("h", "10.30.0.5")
        db = await db_module.get_db()
        try:
            await db.execute(
                "INSERT INTO ipam_reservations (subnet, start_ip, end_ip, reason) "
                "VALUES ('10.30.0.0/24', '10.30.0.5', '10.30.0.9', 'r')"
            )
            await db.commit()
        finally:
            await db.close()
        row = await db_module.snapshot_subnet_utilization("10.30.0.0/24")
        # .5 is both used and reserved → counted once as used; .6-.9 reserved.
        assert row["used"] == 1
        assert row["reserved"] == 4

    asyncio.run(_go())
