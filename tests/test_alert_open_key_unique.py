"""One open monitoring alert per dedup key.

* concurrent create - creates of one key at once give one open row, every
                      occurrence counted, and one notice; with or without
                      a dedup key passed; a create whose lookup missed the
                      row another process just opened counts on it
* unique index      - the database refuses a second open row of a key
* migration 0195    - merges the open duplicates of a key into the newest,
                      keys an open alert that had none, makes the index
                      unique; running it again changes nothing
"""

from __future__ import annotations

import asyncio
import importlib

import pytest
import routes.database as db_module
import routes.db.monitoring as db_monitoring


@pytest.fixture(autouse=True)
def _sent(monkeypatch):
    """A notification hook that records each notice."""
    sent: list[dict] = []

    async def _hook(alert: dict) -> None:
        sent.append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    return sent


async def _host() -> int:
    await db_module.init_db()
    group_id = await db_module.create_group("open-key")
    return await db_module.add_host(group_id, "edge-1", "192.0.2.20")


async def _rows(sql: str, params: tuple = ()) -> list[dict]:
    conn = await db_module.get_db()
    try:
        cursor = await conn.execute(sql, params)
        rows = db_module.rows_to_list(await cursor.fetchall())
        await conn.commit()
        return rows
    finally:
        await conn.close()


async def _sql(sql: str, params: tuple = ()) -> None:
    conn = await db_module.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


async def _open_of(key: str) -> list[dict]:
    return await _rows(
        "SELECT id, occurrence_count FROM monitoring_alerts WHERE dedup_key = ? AND acknowledged = 0", (key,)
    )


async def _create(host_id: int, **kw) -> int:
    return await db_module.create_monitoring_alert(
        host_id=host_id, poll_id=None, alert_type="threshold", metric="cpu", message="m", **kw
    )


# ── concurrent create ───────────────────────────────────────────────────────


async def test_concurrent_creates_of_one_key_give_one_row_and_one_notice(_sent):
    host_id = await _host()
    key = f"{host_id}:cpu:race"
    ids = await asyncio.gather(*(_create(host_id, dedup_key=key) for _ in range(8)))
    assert len(set(ids)) == 1
    [row] = await _open_of(key)
    assert row["id"] == ids[0] and row["occurrence_count"] == 8
    assert [n["alert_id"] for n in _sent] == [ids[0]]


async def test_concurrent_creates_without_a_key_share_the_default_key(_sent):
    host_id = await _host()
    ids = await asyncio.gather(*(_create(host_id) for _ in range(6)))
    assert len(set(ids)) == 1
    [row] = await _open_of(f"{host_id}:cpu:threshold")
    assert row["occurrence_count"] == 6
    assert len(_sent) == 1


async def test_concurrent_creates_racing_a_cooldown_reopen_give_one_open_row(_sent):
    host_id = await _host()
    key = f"{host_id}:cpu:reopen"
    first = await _create(host_id, dedup_key=key)
    await db_module.resolve_monitoring_alerts(key)
    ids = await asyncio.gather(*(_create(host_id, dedup_key=key, cooldown_minutes=10) for _ in range(6)))
    assert set(ids) == {first}
    [row] = await _open_of(key)
    assert row["id"] == first and row["occurrence_count"] == 7
    assert len(_sent) == 1  # the first create only


async def test_a_create_that_loses_the_race_counts_on_the_winner_without_a_notice(monkeypatch, _sent):
    """Another process opened the key between this create's lookup and its
    insert (the lookup is made to miss the open row once): the insert is
    refused, rolled back, and the occurrence counts on the open alert."""
    host_id = await _host()
    key = f"{host_id}:cpu:lost-race"
    winner = await _create(host_id, dedup_key=key)
    real = db_monitoring._bump_or_continue_alert
    calls = {"n": 0}

    async def _stale_first(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return None
        return await real(*args, **kwargs)

    monkeypatch.setattr(db_monitoring, "_bump_or_continue_alert", _stale_first)
    assert await _create(host_id, dedup_key=key) == winner
    assert calls["n"] == 2
    [row] = await _open_of(key)
    assert row["id"] == winner and row["occurrence_count"] == 2
    assert [n["alert_id"] for n in _sent] == [winner]


# ── unique index ────────────────────────────────────────────────────────────


async def test_the_database_refuses_a_second_open_alert_of_a_key():
    host_id = await _host()
    key = f"{host_id}:cpu:direct"
    await _create(host_id, dedup_key=key)
    with pytest.raises(Exception) as exc:
        await _sql(
            """INSERT INTO monitoring_alerts (host_id, alert_type, metric, message, dedup_key)
               VALUES (?, 'threshold', 'cpu', 'm', ?)""",
            (host_id, key),
        )
    assert db_module._is_unique_violation(exc.value)


# ── migration 0195 ──────────────────────────────────────────────────────────


async def _insert_open(host_id: int, key: str, count: int, created: str) -> int:
    [row] = await _rows(
        """INSERT INTO monitoring_alerts
           (host_id, alert_type, metric, message, dedup_key, occurrence_count, created_at)
           VALUES (?, 'threshold', 'cpu', 'm', ?, ?, ?) RETURNING id""",
        (host_id, key, count, created),
    )
    return int(row["id"])


async def _index_def() -> str:
    [row] = await _rows("SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_monitoring_alerts_open_dedup'")
    return str(row["indexdef"])


async def test_migration_0195_merges_duplicates_and_makes_the_index_unique():
    host_id = await _host()
    await _sql("DROP INDEX idx_monitoring_alerts_open_dedup")
    await _sql("CREATE INDEX idx_monitoring_alerts_open_dedup ON monitoring_alerts (dedup_key) WHERE acknowledged = 0")
    key = f"{host_id}:cpu:dup"
    oldest = await _insert_open(host_id, key, 2, "2026-01-01 00:00:00")
    middle = await _insert_open(host_id, key, 3, "2026-01-02 00:00:00")
    newest = await _insert_open(host_id, key, 4, "2026-01-03 00:00:00")
    single = await _insert_open(host_id, f"{host_id}:cpu:single", 5, "2026-01-01 00:00:00")
    keyless = await _insert_open(host_id, "", 1, "2026-01-01 00:00:00")

    migration = importlib.import_module("routes.migrations.0195_alert_open_key_unique")
    conn = await db_module.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # again: nothing changes
    finally:
        await conn.close()

    rows = {
        r["id"]: r
        for r in await _rows(
            "SELECT id, acknowledged, acknowledged_by, cleared_at, occurrence_count, created_at, dedup_key "
            "FROM monitoring_alerts"
        )
    }
    kept = rows[newest]
    assert kept["acknowledged"] == 0 and kept["occurrence_count"] == 9
    assert str(kept["created_at"]).startswith("2026-01-01")
    for closed in (oldest, middle):
        assert rows[closed]["acknowledged"] == 1 and rows[closed]["cleared_at"] is not None
        assert rows[closed]["acknowledged_by"] == f"auto-resolved (duplicate of alert {newest})"
    assert rows[single]["acknowledged"] == 0 and rows[single]["occurrence_count"] == 5
    assert rows[keyless]["dedup_key"] == f"{host_id}:cpu:threshold" and rows[keyless]["acknowledged"] == 0
    assert (await _index_def()).upper().startswith("CREATE UNIQUE INDEX")
    # A new occurrence counts on the kept alert.
    assert await _create(host_id, dedup_key=key) == newest


async def test_a_new_database_has_the_unique_index():
    await db_module.init_db()
    assert (await _index_def()).upper().startswith("CREATE UNIQUE INDEX")
