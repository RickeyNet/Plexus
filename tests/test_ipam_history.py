"""Tests for historical IP allocation tracking (Phase I)."""

from __future__ import annotations

import asyncio
import importlib
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db_module
from netcontrol.routes import state

from mcp_helpers import admin_client, user_client


@pytest.fixture
def hist_db(monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-ipam-history")

    async def _prepare():
        await db_module.init_db()

    asyncio.run(_prepare())


async def _ensure_group(name: str) -> int:
    db = await db_module.get_db()
    try:
        cur = await db.execute("INSERT OR IGNORE INTO inventory_groups (name) VALUES (?)", (name,))
        if cur.lastrowid:
            gid = int(cur.lastrowid)
        else:
            cur2 = await db.execute("SELECT id FROM inventory_groups WHERE name = ?", (name,))
            row = await cur2.fetchone()
            gid = int(row[0])
        await db.commit()
        return gid
    finally:
        await db.close()


def test_add_host_records_assignment(hist_db):
    async def _go():
        gid = await _ensure_group("G1")
        host_id = await db_module.add_host(gid, "rtr1", "10.0.0.5")
        history = await db_module.get_ip_history("10.0.0.5")
        assert len(history) == 1
        assert history[0]["hostname"] == "rtr1"
        assert history[0]["source_type"] == "host"
        assert history[0]["source_ref"] == str(host_id)
        assert history[0]["ended_at"] is None

    asyncio.run(_go())


def test_remove_host_closes_history(hist_db):
    async def _go():
        gid = await _ensure_group("G1")
        host_id = await db_module.add_host(gid, "rtr2", "10.0.0.6")
        await db_module.remove_host(host_id)
        history = await db_module.get_ip_history("10.0.0.6")
        assert len(history) == 1
        assert history[0]["ended_at"] is not None

    asyncio.run(_go())


def test_update_host_changes_ip_creates_release_then_assignment(hist_db):
    async def _go():
        gid = await _ensure_group("G1")
        host_id = await db_module.add_host(gid, "rtr3", "10.0.0.7")
        await db_module.update_host(host_id, "rtr3", "10.0.0.8", "cisco_ios")

        old = await db_module.get_ip_history("10.0.0.7")
        new = await db_module.get_ip_history("10.0.0.8")
        assert len(old) == 1
        assert old[0]["ended_at"] is not None
        assert len(new) == 1
        assert new[0]["ended_at"] is None
        assert new[0]["hostname"] == "rtr3"

    asyncio.run(_go())


def test_find_ip_owner_at_returns_correct_lifespan(hist_db):
    async def _go():
        gid = await _ensure_group("G1")
        await db_module.record_ip_assignment(address="10.1.0.1", hostname="alpha", source_type="host", source_ref="1")
        # Manually backdate started_at
        db = await db_module.get_db()
        try:
            await db.execute(
                "UPDATE ipam_ip_history SET started_at='2024-01-01T00:00:00', "
                "ended_at='2024-06-01T00:00:00' WHERE address='10.1.0.1'"
            )
            await db.execute(
                """INSERT INTO ipam_ip_history (address, hostname, started_at)
                   VALUES ('10.1.0.1', 'beta', '2024-06-01T00:00:01')"""
            )
            await db.commit()
        finally:
            await db.close()

        # Query a date in the alpha window
        owner = await db_module.find_ip_owner_at("10.1.0.1", datetime(2024, 3, 15, 12))
        assert owner is not None
        assert owner["hostname"] == "alpha"

        # Query in the beta window (open)
        owner2 = await db_module.find_ip_owner_at("10.1.0.1", datetime(2025, 1, 1, tzinfo=UTC))
        assert owner2 is not None
        assert owner2["hostname"] == "beta"
        assert owner2["ended_at"] is None

        # Query before any assignment
        owner3 = await db_module.find_ip_owner_at("10.1.0.1", datetime(2020, 1, 1))
        assert owner3 is None

    asyncio.run(_go())


def test_vrf_isolation_in_history(hist_db):
    async def _go():
        await db_module.record_ip_assignment(address="172.16.0.1", hostname="ha", vrf_name="tenant-a")
        await db_module.record_ip_assignment(address="172.16.0.1", hostname="hb", vrf_name="tenant-b")
        a = await db_module.get_ip_history("172.16.0.1", vrf_name="tenant-a")
        b = await db_module.get_ip_history("172.16.0.1", vrf_name="tenant-b")
        assert len(a) == 1
        assert a[0]["hostname"] == "ha"
        assert len(b) == 1
        assert b[0]["hostname"] == "hb"

    asyncio.run(_go())


def test_record_assignment_dedup_same_owner(hist_db):
    async def _go():
        await db_module.record_ip_assignment(address="10.5.0.1", hostname="x", source_type="host", source_ref="9")
        await db_module.record_ip_assignment(address="10.5.0.1", hostname="x", source_type="host", source_ref="9")
        rows = await db_module.get_ip_history("10.5.0.1")
        assert len(rows) == 1

    asyncio.run(_go())


def test_snapshot_subnet_utilization_counts_correctly(hist_db):
    async def _go():
        gid = await _ensure_group("G1")
        # /29 = 6 usable hosts. Add 2.
        await db_module.add_host(gid, "h1", "10.50.0.1")
        await db_module.add_host(gid, "h2", "10.50.0.2")
        # Add a reservation of .3
        await db_module.create_ipam_reservation(
            "10.50.0.0/29",
            start_ip="10.50.0.3",
            end_ip="10.50.0.3",
            reason="lab",
            created_by="t",
        )
        # Add a pending allocation (.4)
        await db_module.allocate_next_ip(subnet="10.50.0.0/29")

        snap = await db_module.snapshot_subnet_utilization("10.50.0.0/29")
        assert snap is not None
        assert snap["total"] == 6
        assert snap["used"] == 2
        assert snap["reserved"] == 1
        assert snap["pending"] == 1
        assert snap["free"] == 2
        assert 49.0 < snap["utilization_pct"] < 67.0

    asyncio.run(_go())


def test_list_subnet_utilization_filters(hist_db):
    async def _go():
        await db_module.snapshot_subnet_utilization("10.60.0.0/30")
        await db_module.snapshot_subnet_utilization("10.61.0.0/30")
        all_rows = await db_module.list_subnet_utilization()
        assert len(all_rows) >= 2

        only = await db_module.list_subnet_utilization(subnet="10.60.0.0/30")
        assert len(only) == 1
        assert only[0]["subnet"] == "10.60.0.0/30"

    asyncio.run(_go())


def test_snapshot_all_subnets_covers_inventory(hist_db):
    async def _go():
        gid = await _ensure_group("G1")
        await db_module.add_host(gid, "h1", "192.168.42.10")
        written = await db_module.snapshot_all_subnet_utilization()
        assert written >= 1
        rows = await db_module.list_subnet_utilization()
        # The /24 inferred from 192.168.42.10 should appear
        assert any(r["subnet"].startswith("192.168.42.") for r in rows)

    asyncio.run(_go())


def test_prune_history_removes_old_closed_rows(hist_db):
    async def _go():
        await db_module.record_ip_assignment(address="10.70.0.1", hostname="old")
        await db_module.record_ip_release(address="10.70.0.1")
        # Backdate ended_at far into the past
        db = await db_module.get_db()
        try:
            await db.execute("UPDATE ipam_ip_history SET ended_at='2000-01-01T00:00:00' WHERE address='10.70.0.1'")
            await db.commit()
        finally:
            await db.close()

        removed = await db_module.prune_ip_history(retention_days=30)
        assert removed == 1
        rows = await db_module.get_ip_history("10.70.0.1")
        assert rows == []

    asyncio.run(_go())


def test_create_local_ipam_allocation_records_history(hist_db):
    async def _go():
        builtin = await db_module.get_or_create_builtin_ipam_source()
        alloc = await db_module.create_local_ipam_allocation(
            source_id=builtin["id"],
            subnet="10.80.0.0/24",
            address="10.80.0.42",
            hostname="srv1",
            description="test",
            created_by="tester",
        )
        assert alloc is not None
        history = await db_module.get_ip_history("10.80.0.42")
        assert len(history) == 1
        assert history[0]["hostname"] == "srv1"
        assert history[0]["source_type"] == "ipam_allocation"

    asyncio.run(_go())


def test_drilldown_rows_carry_the_vrf_their_history_is_read_with(monkeypatch, request):
    """What the drill-down's History action and Utilization trend call: each
    address row names its VRF, the history routes read under it, a host
    name lists its addresses, and a snapshot taken by an admin is listed."""
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    group = admin.post("/api/inventory", json={"name": "hist-lab"})
    assert group.status_code == 201, group.text
    host = admin.post(
        f"/api/inventory/{group.json()['id']}/hosts",
        json={"hostname": "vrf-host-01", "ip_address": "192.0.2.25", "vrf_name": "blue"},
    )
    assert host.status_code == 201, host.text
    alloc = admin.post(
        "/api/ipam/subnets/192.0.2.0/24/allocations", json={"address": "192.0.2.30", "hostname": "nas-01"}
    )
    assert alloc.status_code == 201, alloc.text

    def drill(vrf: str) -> dict[str, dict]:
        detail = admin.get("/api/ipam/subnets/192.0.2.0/24", params={"vrf": vrf}).json()
        return {r["ip_address"]: r for r in detail["allocations"]}

    # Each VRF's drill-down lists its own rows.
    rows = drill("blue")
    assert list(rows) == ["192.0.2.25"]
    assert (rows["192.0.2.25"]["source_type"], rows["192.0.2.25"]["vrf_name"]) == ("inventory", "blue")
    rows = drill("")
    assert list(rows) == ["192.0.2.30"]
    assert (rows["192.0.2.30"]["source_type"], rows["192.0.2.30"]["vrf_name"]) == ("local", "")

    history = admin.get("/api/ipam/history/192.0.2.25?vrf=blue").json()
    assert [(h["hostname"], h["source_type"], h["ended_at"]) for h in history["history"]] == [
        ("vrf-host-01", "host", None)
    ]
    assert admin.get("/api/ipam/history/192.0.2.25").json()["history"] == []
    by_host = admin.get("/api/ipam/history/host/vrf-host-01").json()["history"]
    assert [(h["address"], h["vrf_name"]) for h in by_host] == [("192.0.2.25", "blue")]
    # The UI sends the picked time as UTC ISO-8601 with milliseconds and a Z.
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    owner = admin.get("/api/ipam/history/192.0.2.25/at", params={"when": now, "vrf": "blue"}).json()["owner"]
    assert owner is not None and owner["hostname"] == "vrf-host-01"
    early = admin.get("/api/ipam/history/192.0.2.25/at", params={"when": "2000-01-01T00:00:00.000Z", "vrf": "blue"})
    assert early.json()["owner"] is None

    reader = user_client(admin, "hist-reader", features=["ipam"])
    snap_params = {"subnet": "192.0.2.0/24", "vrf": ""}
    assert reader.post("/api/ipam/utilization/snapshot", params=snap_params).status_code == 403
    taken = admin.post("/api/ipam/utilization/snapshot", params=snap_params)
    assert taken.status_code == 201, taken.text
    listed = reader.get("/api/ipam/utilization", params=snap_params).json()["snapshots"]
    assert [(s["subnet"], s["vrf_name"], s["used"]) for s in listed] == [("192.0.2.0/24", "", 2)]


# ── Times, host names and address spellings ─────────────────────────────────


def _set_lifespan(address: str, started: str, ended: str | None) -> None:
    async def _go() -> None:
        db = await db_module.get_db()
        try:
            await db.execute(
                "UPDATE ipam_ip_history SET started_at = ?, ended_at = ? WHERE address = ?",
                (started, ended, address),
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_go())


def test_who_held_an_address_reads_when_as_a_time_in_any_iso_form(monkeypatch, request):
    """``when`` with another UTC offset, a ``Z`` or a space names the same
    instant as the stored UTC times; text that is no time is a 400."""
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    asyncio.run(
        db_module.record_ip_assignment(
            address="198.51.100.20", hostname="when-host", source_type="host", source_ref="1"
        )
    )
    _set_lifespan("198.51.100.20", "2024-01-01T08:00:00", "2024-01-01T09:00:00")

    def holder(when: str) -> str | None:
        resp = admin.get("/api/ipam/history/198.51.100.20/at", params={"when": when})
        assert resp.status_code == 200, resp.text
        owner = resp.json()["owner"]
        return owner["hostname"] if owner else None

    assert holder("2024-01-01T10:30:00+02:00") == "when-host"  # 08:30 UTC
    assert holder("2024-01-01T09:00:00Z") == "when-host"  # the last instant it was held
    assert holder("2024-01-01T09:00:00.000Z") == "when-host"
    assert holder("2024-01-01 08:30:00") == "when-host"  # a space and no offset: UTC
    assert holder("2024-01-01T09:30:00+02:00") is None  # 07:30 UTC, before
    assert holder("2024-01-01T09:00:01Z") is None
    for bad in ("yesterday", "2024-13-01T00:00:00Z", ""):
        resp = admin.get("/api/ipam/history/198.51.100.20/at", params={"when": bad})
        assert resp.status_code == 400, (bad, resp.text)
        assert "Invalid when" in resp.json()["error"]["message"]


def test_the_history_of_a_host_named_at(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    asyncio.run(
        db_module.record_ip_assignment(address="198.51.100.21", hostname="at", source_type="host", source_ref="2")
    )
    resp = admin.get("/api/ipam/history/host/at")
    assert resp.status_code == 200, resp.text
    assert [(h["address"], h["hostname"]) for h in resp.json()["history"]] == [("198.51.100.21", "at")]


def test_an_ipv6_address_written_two_ways_has_one_history(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    asyncio.run(
        db_module.record_ip_assignment(
            address="2001:0DB8:0:0::1", hostname="v6-host", source_type="host", source_ref="3"
        )
    )
    [stored] = asyncio.run(db_module.get_ip_history("2001:db8::1"))
    assert stored["address"] == "2001:db8::1"

    body = admin.get("/api/ipam/history/2001:0db8:0000::1").json()
    assert body["address"] == "2001:db8::1"
    assert [h["hostname"] for h in body["history"]] == ["v6-host"]
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    owner = admin.get("/api/ipam/history/2001:DB8::1/at", params={"when": now}).json()["owner"]
    assert owner is not None and owner["hostname"] == "v6-host"

    # The release, spelled a third way, closes the same row.
    assert asyncio.run(db_module.record_ip_release(address="2001:db8:0::1", note="gone")) == 1
    [closed] = asyncio.run(db_module.get_ip_history("2001:0db8::0001"))
    assert closed["ended_at"] is not None and closed["note"] == "gone"


def test_migration_0180_rewrites_history_addresses_canonically(hist_db):
    async def _go() -> list[tuple[str, str]]:
        db = await db_module.get_db()
        try:
            for address, hostname in (
                ("2001:0DB8:0:0::5", "old-v6"),
                ("198.51.100.5", "plain-v4"),
                ("198.51.100.6/24", "with-length"),
                ("not-an-address", "odd-row"),
            ):
                await db.execute(
                    "INSERT INTO ipam_ip_history (address, hostname, started_at) VALUES (?, ?, ?)",
                    (address, hostname, "2024-01-01T00:00:00"),
                )
            await db.commit()
            migration = importlib.import_module("routes.migrations.0180_ipam_history_canonical_address")
            await migration.up(db)
            await migration.up(db)  # again: nothing changes
            cur = await db.execute("SELECT hostname, address FROM ipam_ip_history ORDER BY hostname")
            return [(r["hostname"], r["address"]) for r in await cur.fetchall()]
        finally:
            await db.close()

    assert asyncio.run(_go()) == [
        ("odd-row", "not-an-address"),
        ("old-v6", "2001:db8::5"),
        ("plain-v4", "198.51.100.5"),
        ("with-length", "198.51.100.6"),
    ]
