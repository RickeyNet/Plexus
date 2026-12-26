"""State captures linked to upgrade devices and config backups (migration
0229): the storage, the query functions, what deleting a campaign, a host or
a backup leaves, and the one capture function on an open session."""

from __future__ import annotations

import importlib

import netcontrol.routes.state_captures as captures
import routes.database as db

import pg_raw

IOS = "cisco_ios"
ROUTES = "S*    0.0.0.0/0 [1/0] via 192.0.2.1\n"
PORTS = "Gi0/1  up   up     core\n"


class OpenSession:
    """A session the caller holds: answers show commands, counts logins."""

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[str] = []
        self.fail = fail
        self.disconnected = False

    def send_command(self, command: str, **_options) -> str:
        if self.fail:
            raise TimeoutError("no answer")
        self.sent.append(command)
        return {"show ip route": ROUTES, "show interfaces description": PORTS}.get(command, "")

    def disconnect(self) -> None:
        self.disconnected = True


async def _device(*, host: bool = True) -> tuple[int, int, int | None, int | None]:
    """A campaign with one device: campaign id, device id, host id, backup id."""
    group = await db.create_group("Links", "")
    host_id = await db.add_host(group, "sw-links", "192.0.2.10", IOS, address_confirmed=True) if host else None
    campaign = await db.create_upgrade_campaign("Links", "", {}, {}, "tester")
    device = await db.add_upgrade_device(campaign, host_id, "192.0.2.10", "sw-links")
    backup = await db.create_config_backup(None, host_id, "hostname sw-links", "upgrade") if host_id else None
    return campaign, device, host_id, backup


def _host_row(host_id: int | None, backup: int | None) -> dict:
    return {"id": host_id, "hostname": "sw-links", "ip_address": "192.0.2.10", "device_type": IOS,
            "config_backup_id": backup}  # fmt: skip


async def test_the_migration_adds_the_links_and_runs_twice() -> None:
    migration = importlib.import_module("routes.migrations.0229_state_capture_upgrade_links")
    _campaign, device, host_id, backup = await _device()
    capture, _rows = await db.create_state_capture(
        name="", group_id=None, created_by="t", hosts=[_host_row(host_id, backup)], upgrade_device_id=device,
        phase="before",
    )  # fmt: skip
    conn = await db.get_db()
    try:
        await conn.execute("ALTER TABLE upgrade_devices DROP COLUMN state_verdict")
        await conn.execute("ALTER TABLE state_captures DROP COLUMN upgrade_device_id")
        await conn.execute("ALTER TABLE state_capture_hosts DROP COLUMN config_backup_id")
        await conn.commit()
        await migration.up(conn)
        await migration.up(conn)  # a restart before it was recorded
    finally:
        await conn.close()
    assert "state_verdict" in await pg_raw.table_columns("upgrade_devices")
    assert "upgrade_device_id" in await pg_raw.table_columns("state_captures")
    assert "config_backup_id" in await pg_raw.table_columns("state_capture_hosts")
    # Old captures stay, linked to nothing; the new device columns start empty.
    got = await db.get_state_capture(capture)
    assert got is not None and got["id"] == capture
    assert await pg_raw.fetchval("SELECT upgrade_device_id FROM state_captures WHERE id = $1", capture) is None
    assert await pg_raw.fetchval("SELECT state_verdict FROM upgrade_devices WHERE id = $1", device) == ""
    # The restored links still act: a deleted backup empties its link.
    await db.delete_config_backup(backup)
    assert (
        await pg_raw.fetchval("SELECT config_backup_id FROM state_capture_hosts WHERE capture_id = $1", capture) is None
    )


async def test_deleting_a_backup_a_host_or_a_campaign_leaves_no_broken_link() -> None:
    campaign, device, host_id, backup = await _device()
    capture, rows = await db.create_state_capture(
        name="", group_id=None, created_by="t", hosts=[_host_row(host_id, backup)], upgrade_device_id=device,
        phase="before",
    )  # fmt: skip
    link = "SELECT config_backup_id FROM state_capture_hosts WHERE capture_id = $1"
    assert await pg_raw.fetchval(link, capture) == backup
    await db.delete_config_backup(backup)
    assert await pg_raw.fetchval(link, capture) is None
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM state_captures WHERE id = $1", capture) == 1
    await db.remove_host(host_id)
    host = await pg_raw.fetchval("SELECT host_id FROM state_capture_hosts WHERE id = $1", rows[host_id])
    assert host is None
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM state_captures WHERE id = $1", capture) == 1
    await db.delete_upgrade_campaign(campaign)
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM state_captures WHERE id = $1", capture) == 0
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM state_capture_hosts WHERE capture_id = $1", capture) == 0


async def test_the_pair_shown_is_the_newest_before_and_the_after_since() -> None:
    _campaign, device, host_id, backup = await _device()
    hosts = [_host_row(host_id, backup)]

    async def take(phase: str) -> int:
        capture, _ = await db.create_state_capture(
            name="", group_id=None, created_by="t", hosts=hosts, upgrade_device_id=device, phase=phase
        )
        return capture

    assert await db.get_upgrade_state_captures(device) == (None, None)
    first_before = await take("before")
    first_after = await take("after")
    second_before = await take("before")
    before, after = await db.get_upgrade_state_captures(device)
    assert (before["id"], after) == (second_before, None)  # activated again: no after yet
    second_after = await take("after")
    before, after = await db.get_upgrade_state_captures(device)
    assert (before["id"], after["id"]) == (second_before, second_after)
    assert first_before < first_after < second_before


async def test_an_address_only_device_is_stored_with_no_host_and_no_backup() -> None:
    _campaign, device, _host, _backup = await _device(host=False)
    capture, rows = await db.create_state_capture(
        name="", group_id=None, created_by="t", hosts=[_host_row(None, None)], upgrade_device_id=device,
        phase="before",
    )  # fmt: skip
    assert list(rows) == [-1]
    row = await pg_raw.fetchval("SELECT config_backup_id FROM state_capture_hosts WHERE id = $1", rows[-1])
    assert row is None
    assert await pg_raw.fetchval("SELECT host_id FROM state_capture_hosts WHERE id = $1", rows[-1]) is None
    assert capture


async def test_an_address_only_before_and_after_pair_reads_back_whole() -> None:
    _campaign, device, _host, _backup = await _device(host=False)
    ids = []
    for phase, state in (("before", {"routes": {"count": 1}}), ("after", {"routes": {"count": 2}})):
        capture, rows = await db.create_state_capture(
            name="", group_id=None, created_by="t", hosts=[_host_row(None, None)], upgrade_device_id=device,
            phase=phase,
        )  # fmt: skip
        await db.finish_state_capture_host(rows[-1], "success", "", {}, state)
        await db.finish_state_capture(capture)
        ids.append(capture)
    before, after = await db.get_upgrade_state_captures(device)
    assert (before["id"], after["id"]) == tuple(ids)
    for capture, count in zip(ids, (1, 2), strict=True):
        assert await db.get_state_capture_states(capture) == []  # inventory callers key by host_id
        (row,) = await db.get_state_capture_states(capture, include_address_only=True)
        assert row["host_id"] is None and row["hostname"] == "sw-links"
        assert row["state"] == {"routes": {"count": count}}
        assert await db.get_state_capture_states(capture, group_ids=[1], include_address_only=True) == []


async def test_upgrade_captures_stay_out_of_the_list_and_of_retention() -> None:
    _campaign, device, host_id, backup = await _device()
    capture, rows = await db.create_state_capture(
        name="", group_id=None, created_by="t", hosts=[_host_row(host_id, backup)], upgrade_device_id=device,
        phase="before",
    )  # fmt: skip
    await db.finish_state_capture_host(rows[host_id], "success", "", {}, {})
    await db.finish_state_capture(capture)
    assert capture not in [c["id"] for c in await db.list_state_captures()]
    assert await db.get_state_capture(capture) is None  # nor can its id open it
    await pg_raw.execute("UPDATE state_captures SET created_at = '2000-01-01 00:00:00' WHERE id = $1", capture)
    await db.delete_expired_state_captures(30)
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM state_captures WHERE id = $1", capture) == 1
    await db.set_state_capture_host_backup(rows[host_id], None)
    states = await db.get_state_capture_states(capture)
    assert [s["config_backup_id"] for s in states] == [None]


async def test_capture_for_upgrade_reads_on_the_open_session_and_stores_it() -> None:
    _campaign, device, host_id, backup = await _device()
    session = OpenSession()
    got = await captures.capture_for_upgrade(
        device, "before", session, IOS, {"id": host_id, "hostname": "sw-links", "ip_address": "192.0.2.10"},
        user="tester", config_backup_id=backup,
    )  # fmt: skip
    assert got["status"] in {"success", "partial"}
    assert "show ip route" in session.sent and not session.disconnected
    before, _ = await db.get_upgrade_state_captures(device)
    assert before is not None and before["phase"] == "before"
    assert before["status"] in {"success", "partial"}
    assert (
        await pg_raw.fetchval(
            "SELECT config_backup_id FROM state_capture_hosts WHERE capture_id = $1", got["capture_id"]
        )
        == backup
    )


async def test_a_session_that_answers_nothing_stores_a_failed_capture() -> None:
    _campaign, device, host_id, _backup = await _device()
    got = await captures.capture_for_upgrade(
        device,
        "after",
        OpenSession(fail=True),
        IOS,
        {"id": host_id, "hostname": "sw-links", "ip_address": "192.0.2.10"},
    )
    assert got["status"] == "failed"
    _before, after = await db.get_upgrade_state_captures(device)
    assert after is None  # no before yet, so no pair
    assert (
        await pg_raw.fetchval("SELECT status FROM state_capture_hosts WHERE capture_id = $1", got["capture_id"])
        == "failed"
    )
