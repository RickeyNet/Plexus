"""30-minute rollups of the interface time series (migration 0146).

The 7 d and 30 d interface charts read ``interface_ts_rollups`` for the
buckets ``interface_ts_rollup_coverage`` covers and raw samples elsewhere.
These tests pin that both paths give the same buckets, that the rollup is
idempotent and safe in two processes, that it waits for history migration
0144 is still moving, and that retention, host deletion and the migration
treat the new tables like the raw one.
"""

from __future__ import annotations

import asyncio
import importlib
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db_module
import routes.db.metrics as metrics_db
from netcontrol import sample_history
from netcontrol.routes import metrics_engine

import pg_raw

migration = importlib.import_module("routes.migrations.0146_interface_ts_rollups")

FMT = "%Y-%m-%d %H:%M:%S"
WIDTH = db_module.INTERFACE_ROLLUP_SECONDS
_IFTS_INSERT = (
    "INSERT INTO interface_ts (host_id, if_index, if_name, if_speed_mbps, in_octets, out_octets,"
    " in_rate_bps, out_rate_bps, utilization_pct, sampled_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(metrics_engine, "INTERFACE_ROLLUP_PAUSE_SECONDS", 0)
    monkeypatch.setattr(sample_history, "_complete", set())


def _ts(dt: datetime) -> str:
    return dt.strftime(FMT)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


async def _host(name: str, address: str) -> int:
    groups = {g["name"]: g["id"] for g in await db_module.get_all_groups()}
    gid = groups.get("rollup-group") or await db_module.create_group("rollup-group")
    return await db_module.add_host(gid, name, address)


async def _insert(rows: list[tuple]) -> None:
    db = await db_module.get_db()
    try:
        await db.executemany(_IFTS_INSERT, rows)
        await db.commit()
    finally:
        await db.close()


def _samples(host: int, now: datetime, days: int = 8) -> list[tuple]:
    """Two interfaces at 5-minute samples over ``days``: no rates on the
    first sample, no utilization on every seventh, a 3-hour gap two days
    ago, and interface 2 renamed and sped up four days ago."""
    rows: list[tuple] = []
    start = now - timedelta(days=days)
    gap = (now - timedelta(days=2), now - timedelta(days=2) + timedelta(hours=3))
    renamed = now - timedelta(days=4)
    for if_index in (1, 2):
        i = 0
        at = start + timedelta(seconds=37)
        while at <= now:
            if not gap[0] <= at < gap[1]:
                name, speed = f"Gi0/{if_index}", 1000
                if if_index == 2 and at >= renamed:
                    name, speed = "Te0/2", 10000
                rate = None if i == 0 else float((i * 7919) % 1000) + if_index / 3
                util = None if i % 7 == 0 else float(i % 100) / 3
                rows.append((host, if_index, name, speed, i * 1000, i * 3000, rate, rate and rate / 2, util, _ts(at)))
            i += 1
            at += timedelta(minutes=5)
    return rows


async def _roll_up_all() -> dict:
    """Passes until the coverage reaches its floor."""
    for _ in range(50):
        result = await metrics_engine.run_interface_rollup(budget_seconds=60)
        coverage = await db_module.get_interface_rollup_coverage()
        floor = await metrics_engine._interface_rollup_floor(coverage["now"])
        if floor is not None and coverage["covered_from"] <= floor:
            return result
    raise AssertionError("the backfill did not finish")


def _keyed(rows: list[dict]) -> dict:
    return {(r["host_id"], r["if_index"], r["sampled_at"]): r for r in rows}


def _assert_same(raw: list[dict], rolled: list[dict]) -> None:
    assert [(r["if_index"], r["sampled_at"]) for r in rolled] == [(r["if_index"], r["sampled_at"]) for r in raw]
    by_key = _keyed(raw)
    for row in rolled:
        expected = by_key[(row["host_id"], row["if_index"], row["sampled_at"])]
        assert set(row) == set(expected)
        for exact in ("if_name", "if_speed_mbps", "in_octets", "out_octets", "sample_count"):
            assert row[exact] == expected[exact], (exact, row, expected)
        for avg in ("in_rate_bps", "out_rate_bps", "utilization_pct"):
            if expected[avg] is None:
                assert row[avg] is None, (avg, row)
            else:
                assert row[avg] == pytest.approx(expected[avg], rel=1e-9, abs=1e-9), (avg, row, expected)


async def test_rollup_buckets_match_the_raw_buckets(monkeypatch):
    now = _now()
    first = await _host("rollup-a.example.com", "192.0.2.31")
    second = await _host("rollup-b.example.com", "192.0.2.32")
    await _insert(_samples(first, now) + _samples(second, now, days=3))
    expected: dict[tuple[int, str], dict] = {}
    for host in (first, second):
        for rng in ("7d", "30d"):
            span, bucket = metrics_engine._INTERFACE_TS_RANGES[rng]
            start = _ts(now - span)
            expected[(host, rng)] = await db_module.query_interface_ts_series(host, start, bucket_seconds=bucket)

    result = await _roll_up_all()
    assert result["covered_to"] is not None
    coverage = await db_module.get_interface_rollup_coverage()
    # The newest closed bucket is covered; the open one is not.
    assert coverage["covered_to"] <= (now - datetime(1970, 1, 1)).total_seconds()
    assert coverage["covered_to"] % WIDTH == 0
    stored = await pg_raw.fetchval("SELECT COUNT(*) FROM interface_ts_rollups")
    assert stored > 0

    calls: list[str] = []
    original = db_module._PostgresConnectionCompat.execute

    async def _counting(self, query, params=()):
        calls.append(query)
        return await original(self, query, params)

    monkeypatch.setattr(db_module._PostgresConnectionCompat, "execute", _counting)
    for host in (first, second):
        for rng in ("7d", "30d"):
            span, bucket = metrics_engine._INTERFACE_TS_RANGES[rng]
            start = _ts(now - span)
            calls.clear()
            got = await db_module.query_interface_ts_series(host, start, bucket_seconds=bucket)
            assert any("FROM interface_ts_rollups" in q for q in calls), rng
            _assert_same(expected[(host, rng)]["data"], got["data"])
            assert got["latest"] == expected[(host, rng)]["latest"]
            # The open bucket is there, from the raw samples.
            assert got["data"][-1]["sampled_at"] == expected[(host, rng)]["data"][-1]["sampled_at"]
    # One interface only.
    span, bucket = metrics_engine._INTERFACE_TS_RANGES["7d"]
    single = await db_module.query_interface_ts_series(first, _ts(now - span), bucket_seconds=bucket, if_index=2)
    _assert_same([r for r in expected[(first, "7d")]["data"] if r["if_index"] == 2], single["data"])
    # The 24 h buckets (5 minutes) are not a multiple of the rollup width.
    span, bucket = metrics_engine._INTERFACE_TS_RANGES["24h"]
    calls.clear()
    await db_module.query_interface_ts_series(first, _ts(now - span), bucket_seconds=bucket)
    assert not any("interface_ts_rollups" in q for q in calls)


async def test_the_chart_reads_raw_rows_until_the_coverage_reaches_the_range():
    now = _now()
    host = await _host("rollup-c.example.com", "192.0.2.33")
    await _insert(_samples(host, now, days=2))
    span, bucket = metrics_engine._INTERFACE_TS_RANGES["7d"]
    start = _ts(now - span)
    raw = await db_module.query_interface_ts_series(host, start, bucket_seconds=bucket)
    # A first pass with no time for the backfill: the coverage starts at the
    # newest closed edge, so the 7 d range is not covered and reads raw rows.
    await metrics_engine.run_interface_rollup(budget_seconds=0)
    coverage = await db_module.get_interface_rollup_coverage()
    assert coverage["covered_from"] == coverage["covered_to"]
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM interface_ts_rollups") == 0
    db = await db_module.get_db(read_only=True)
    try:
        assert await metrics_db._interface_rollup_span(db, start) is None
    finally:
        await db.close()
    assert (await db_module.query_interface_ts_series(host, start, bucket_seconds=bucket)) == raw


async def test_rollup_is_idempotent_and_safe_in_two_processes():
    now = _now()
    host = await _host("rollup-d.example.com", "192.0.2.34")
    rows = _samples(host, now, days=1)
    await _insert(rows)
    first, second = await asyncio.gather(
        metrics_engine.run_interface_rollup(budget_seconds=60),
        metrics_engine.run_interface_rollup(budget_seconds=60),
    )
    await _roll_up_all()
    coverage = await db_module.get_interface_rollup_coverage()
    stored = await pg_raw.fetch(
        "SELECT if_index, extract(epoch FROM bucket_start) AS at, sample_count FROM interface_ts_rollups"
    )
    keys = [(r["if_index"], float(r["at"])) for r in stored]
    assert len(keys) == len(set(keys))
    epoch = datetime(1970, 1, 1)
    expected: dict[tuple[int, float], int] = {}
    for row in rows:
        at = (datetime.strptime(row[9], FMT) - epoch).total_seconds()
        edge = at // WIDTH * WIDTH
        if coverage["covered_from"] <= edge < coverage["covered_to"]:
            expected[(row[1], edge)] = expected.get((row[1], edge), 0) + 1
    assert {(r["if_index"], float(r["at"])): r["sample_count"] for r in stored} == expected
    assert first["written"] + second["written"] <= len(expected)
    # Running again writes nothing.
    assert (await metrics_engine.run_interface_rollup(budget_seconds=60))["written"] == 0


async def test_a_span_that_does_not_adjoin_the_coverage_leaves_it_alone():
    await db_module.rollup_interface_ts(10 * WIDTH, 12 * WIDTH)
    await db_module.rollup_interface_ts(20 * WIDTH, 22 * WIDTH)
    coverage = await db_module.get_interface_rollup_coverage()
    assert (coverage["covered_from"], coverage["covered_to"]) == (10 * WIDTH, 12 * WIDTH)
    # A span that adjoins widens it; one past its end still does not.
    await db_module.rollup_interface_ts(12 * WIDTH, 20 * WIDTH)
    await db_module.rollup_interface_ts(21 * WIDTH, 22 * WIDTH)
    coverage = await db_module.get_interface_rollup_coverage()
    assert (coverage["covered_from"], coverage["covered_to"]) == (10 * WIDTH, 20 * WIDTH)
    await db_module.rollup_interface_ts(20 * WIDTH, 22 * WIDTH)
    coverage = await db_module.get_interface_rollup_coverage()
    assert (coverage["covered_from"], coverage["covered_to"]) == (10 * WIDTH, 22 * WIDTH)


async def test_rollup_waits_for_history_that_is_still_moving(monkeypatch):
    now = _now()
    host = await _host("rollup-e.example.com", "192.0.2.35")
    await _insert(_samples(host, now, days=2))
    swapped = now - timedelta(hours=20, minutes=10)

    async def moving(table, since=None):
        return False

    async def swap_time(table):
        return _ts(swapped) + "+00"

    monkeypatch.setattr(metrics_engine, "history_complete", moving)
    monkeypatch.setattr(db_module, "get_sample_move_swapped_at", swap_time)
    await _roll_up_all()
    coverage = await db_module.get_interface_rollup_coverage()
    swap_edge = -((-(swapped - datetime(1970, 1, 1)).total_seconds()) // WIDTH) * WIDTH
    # No bucket that starts before the swap: it may still gain moved rows.
    assert coverage["covered_from"] == swap_edge
    oldest = await pg_raw.fetchval("SELECT MIN(extract(epoch FROM bucket_start)) FROM interface_ts_rollups")
    assert float(oldest) >= swap_edge

    # Once the move is done, the backfill goes on below the swap.
    monkeypatch.undo()
    monkeypatch.setattr(metrics_engine, "INTERFACE_ROLLUP_PAUSE_SECONDS", 0)
    await _roll_up_all()
    oldest = await pg_raw.fetchval("SELECT MIN(extract(epoch FROM bucket_start)) FROM interface_ts_rollups")
    assert float(oldest) < swap_edge - 24 * 3600


async def test_rollup_does_nothing_while_the_swap_time_is_unknown(monkeypatch):
    host = await _host("rollup-f.example.com", "192.0.2.36")
    await _insert(_samples(host, _now(), days=1))

    async def moving(table, since=None):
        return False

    async def unknown(table):
        return "9999-12-31 00:00:00+00"

    monkeypatch.setattr(metrics_engine, "history_complete", moving)
    monkeypatch.setattr(db_module, "get_sample_move_swapped_at", unknown)
    result = await metrics_engine.run_interface_rollup(budget_seconds=60)
    assert result["written"] == 0
    assert (await db_module.get_interface_rollup_coverage())["covered_to"] is None


async def test_retention_and_host_deletion_remove_rollups():
    now = _now()
    keep = await _host("rollup-g.example.com", "192.0.2.37")
    gone = await _host("rollup-h.example.com", "192.0.2.38")
    old = now - timedelta(days=40)
    await _insert(
        [
            (keep, 1, "Gi0/1", 1000, 1, 1, 1.0, 1.0, 1.0, _ts(old)),
            (keep, 1, "Gi0/1", 1000, 1, 1, 1.0, 1.0, 1.0, _ts(now - timedelta(hours=2))),
            (gone, 1, "Gi0/1", 1000, 1, 1, 1.0, 1.0, 1.0, _ts(now - timedelta(hours=2))),
        ]
    )
    epoch = datetime(1970, 1, 1)
    edge = (old - epoch).total_seconds() // WIDTH * WIDTH
    assert await db_module.rollup_interface_ts(edge, (now - epoch).total_seconds() // WIDTH * WIDTH) == 3

    result = await metrics_engine.run_retention_cleanup()
    assert result["interface_ts_rollups_deleted"] == 1
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM interface_ts_rollups") == 2
    await db_module.remove_host(gone)
    hosts = [r["host_id"] for r in await pg_raw.fetch("SELECT host_id FROM interface_ts_rollups")]
    assert hosts == [keep]


async def test_migration_creates_the_tables_a_fresh_database_has():
    async def shape() -> dict:
        out = {}
        for table in ("interface_ts_rollups", "interface_ts_rollup_coverage"):
            columns = [
                tuple(r)
                for r in await pg_raw.fetch(
                    """SELECT column_name, data_type, column_default, is_nullable FROM information_schema.columns
                       WHERE table_schema = current_schema() AND table_name = $1 ORDER BY ordinal_position""",
                    table,
                )
            ]
            indexes = {
                r["indexname"]: r["indexdef"]
                for r in await pg_raw.fetch("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = $1", table)
            }
            constraints = {
                r["conname"]: r["def"]
                for r in await pg_raw.fetch(
                    "SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint WHERE conrelid = to_regclass($1)",
                    table,
                )
            }
            out[table] = (columns, indexes, constraints)
        return out

    async def migrate() -> None:
        db = await db_module.get_db()
        try:
            await migration.up(db)
        finally:
            await db.close()

    fresh = await shape()
    assert "fk_interface_ts_rollups_host_id_hosts" in fresh["interface_ts_rollups"][2]
    await migrate()  # over the SCHEMA tables: no change
    assert await shape() == fresh
    await pg_raw.execute("DROP TABLE interface_ts_rollups, interface_ts_rollup_coverage")
    await migrate()
    assert await shape() == fresh
    # The next start's SCHEMA pass adds nothing either.
    await db_module.init_db()
    assert await shape() == fresh
    assert migration.VERSION == 146


# ── Window aggregates (top interfaces, interface report) ────────────────────


def _edge(at: datetime) -> float:
    return (at - datetime(1970, 1, 1)).total_seconds() // WIDTH * WIDTH


def _assert_same_report(raw: list[dict], rolled: list[dict]) -> None:
    assert [(r["hostname"], r["if_index"]) for r in rolled] == [(r["hostname"], r["if_index"]) for r in raw]
    for row, expected in zip(rolled, raw, strict=True):
        assert set(row) == set(expected)
        for exact in ("ip_address", "if_name", "if_speed_mbps", "samples", "peak_in_bps", "peak_out_bps", "peak_util"):
            assert row[exact] == expected[exact], (exact, row, expected)
        for avg in ("avg_in_bps", "avg_out_bps", "avg_util"):
            # Both are rounded to 2 places; the sums may differ in the last bit.
            assert row[avg] == pytest.approx(expected[avg], abs=0.011), (avg, row, expected)


async def test_window_aggregates_read_the_rollups_and_match_the_raw_rows(monkeypatch):
    now = _now()
    first = await _host("window-a.example.com", "192.0.2.41")
    second = await _host("window-b.example.com", "192.0.2.42")
    # A host with no samples has no row either way.
    await _host("window-c.example.com", "192.0.2.43")
    await _insert(_samples(first, now) + _samples(second, now, days=3))
    # A sample without rates, in a bucket that will be rolled up, under a
    # name and speed no rated sample has: the top list leaves it out, the
    # report counts it.
    at = now - timedelta(days=3, seconds=50)
    await _insert([(first, 1, "Zz0/1", 99999, 1, 1, None, None, None, _ts(at))])
    gid = {g["name"]: g["id"] for g in await db_module.get_all_groups()}["rollup-group"]

    starts = {days: _ts(now - timedelta(days=days)) for days in (1, 7, 30)}

    async def read_all() -> dict:
        out: dict = {}
        for days, start in starts.items():
            out[("top", days)] = await db_module.get_top_interfaces_by_bandwidth(start=start, limit=10)
            out[("top-scoped", days)] = await db_module.get_top_interfaces_by_bandwidth(
                start=start, limit=1, group_ids=[gid]
            )
            out[("top-none", days)] = await db_module.get_top_interfaces_by_bandwidth(start=start, group_ids=[])
            out[("report", days)] = await db_module.generate_interface_report_data(days=days)
            out[("report-host", days)] = await db_module.generate_interface_report_data(host_id=first, days=days)
            out[("report-group", days)] = await db_module.generate_interface_report_data(group_id=gid, days=days)
        return out

    expected = await read_all()
    assert expected[("top", 7)] and expected[("report", 30)]
    assert expected[("top-none", 7)] == []
    names = {(t["host_id"], t["if_index"]): t["if_name"] for t in expected[("top", 7)]}
    assert names[(first, 1)] == "Gi0/1"
    assert {r["if_name"] for r in expected[("report-host", 7)]} == {"Zz0/1", "Te0/2"}

    # Roll up from before the 30 d start to a day ago: the partial bucket
    # after each start and the last day stay on raw rows.
    await db_module.rollup_interface_ts(_edge(now - timedelta(days=31)), _edge(now - timedelta(days=1)))
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM interface_ts_rollups") > 0

    calls: list[str] = []
    original = db_module._PostgresConnectionCompat.execute

    async def _counting(self, query, params=()):
        calls.append(query)
        return await original(self, query, params)

    monkeypatch.setattr(db_module._PostgresConnectionCompat, "execute", _counting)
    got = await read_all()
    assert any("FROM interface_ts_rollups" in q for q in calls)
    for key, rows in got.items():
        if key[0].startswith("top"):
            assert rows == expected[key], key
        else:
            _assert_same_report(expected[key], rows)

    # The 1 d window reads raw rows only: the rollups cover less than a day.
    for days in (1, 7):
        calls.clear()
        await db_module.get_top_interfaces_by_bandwidth(start=starts[days], limit=10)
        await db_module.generate_interface_report_data(days=days)
        assert any("interface_ts_rollups" in q for q in calls) == (days == 7), days


async def test_window_aggregates_read_raw_rows_while_the_coverage_is_short(monkeypatch):
    now = _now()
    host = await _host("window-d.example.com", "192.0.2.44")
    await _insert(_samples(host, now, days=2))
    start = _ts(now - timedelta(days=7))
    raw_top = await db_module.get_top_interfaces_by_bandwidth(start=start)
    raw_report = await db_module.generate_interface_report_data(days=7)
    # Coverage that does not reach back to the window start, then coverage
    # of half a day that does: neither is read.
    await db_module.rollup_interface_ts(_edge(now - timedelta(days=2)), _edge(now - timedelta(hours=1)))
    calls: list[str] = []
    original = db_module._PostgresConnectionCompat.execute

    async def _counting(self, query, params=()):
        calls.append(query)
        return await original(self, query, params)

    monkeypatch.setattr(db_module._PostgresConnectionCompat, "execute", _counting)
    assert await db_module.get_top_interfaces_by_bandwidth(start=start) == raw_top
    assert await db_module.generate_interface_report_data(days=7) == raw_report
    assert not any("FROM interface_ts_rollups" in q for q in calls)

    await pg_raw.execute("DELETE FROM interface_ts_rollup_coverage")
    await pg_raw.execute("DELETE FROM interface_ts_rollups")
    await db_module.rollup_interface_ts(_edge(now - timedelta(days=8)), _edge(now - timedelta(days=7, hours=-12)))
    assert await db_module.get_top_interfaces_by_bandwidth(start=start) == raw_top
    assert await db_module.generate_interface_report_data(days=7) == raw_report
    assert not any("FROM interface_ts_rollups" in q for q in calls)
