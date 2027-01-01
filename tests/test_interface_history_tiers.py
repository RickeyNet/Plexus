"""Interface history tiers (migration 0200, ``netcontrol/interface_history.py``).

``interface_ts`` is partitioned by UTC day: retention drops a day's
partition, and rows no day partition holds wait in the default one until
theirs is created. The hourly and daily tiers are rolled up from the raw
samples with a 95th percentile per interface and bucket, and the three
retention periods are monitoring settings. The migration is tested on a
seeded table of the shape the previous build has; its rows come back
through the background history move.
"""

from __future__ import annotations

import asyncio
import importlib
from datetime import UTC, date, datetime, timedelta

import netcontrol.app as app_module
import pytest
import routes.database as db_module
from netcontrol import interface_history, sample_history
from netcontrol.routes import metrics_engine, state
from starlette.testclient import TestClient

import pg_raw
from mcp_helpers import admin_client

migration = importlib.import_module("routes.migrations.0200_interface_history_tiers")

FMT = "%Y-%m-%d %H:%M:%S"
_INSERT = (
    "INSERT INTO interface_ts (host_id, if_index, if_name, if_speed_mbps, in_octets, out_octets,"
    " in_rate_bps, out_rate_bps, utilization_pct, sampled_at) VALUES ($1, $2, 'Gi0/1', 1000, 0, 0, $3, $4, $5, $6)"
)


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(sample_history, "_complete", set())
    monkeypatch.setattr(sample_history, "BATCH_PAUSE_SECONDS", 0)
    monkeypatch.setattr(interface_history, "TIER_PAUSE_SECONDS", 0)
    monkeypatch.setattr(state, "MONITORING_CONFIG", dict(state.MONITORING_DEFAULTS))


async def _host(name: str = "tier-sw.example.com", address: str = "192.0.2.40") -> int:
    groups = {g["name"]: g["id"] for g in await db_module.get_all_groups()}
    gid = groups.get("tier-group") or await db_module.create_group("tier-group")
    return await db_module.add_host(gid, name, address)


async def _sample(host_id: int, at: datetime, in_bps: float | None, if_index: int = 1, out_bps: float | None = None):
    await pg_raw.execute(_INSERT, host_id, if_index, in_bps, out_bps, None, at)


async def _partition_of(row_id: int) -> str:
    return await pg_raw.fetchval("SELECT tableoid::regclass::text FROM interface_ts WHERE id = $1", row_id)


def _p95(values: list[float]) -> float:
    """PostgreSQL's percentile_cont(0.95): linear between closest ranks."""
    ordered = sorted(values)
    pos = 0.95 * (len(ordered) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _hour(dt: datetime) -> datetime:
    return dt.replace(minute=0, second=0, microsecond=0)


# ── The partitioned table ────────────────────────────────────────────────────


async def test_a_new_database_has_interface_ts_partitioned_by_day():
    assert await pg_raw.fetchval("SELECT relkind::text FROM pg_class WHERE relname = 'interface_ts'") == "p"
    key = await pg_raw.fetchval(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'interface_ts'::regclass AND contype = 'p'"
    )
    assert key == "PRIMARY KEY (id, sampled_at)"
    names = {p["name"] for p in await db_module.list_interface_ts_partitions()}
    today = datetime.now(UTC).date()
    assert db_module.INTERFACE_TS_DEFAULT_PARTITION in names
    # The test database is made when the test session starts, which may be
    # the UTC day before this test runs: its partitions count from that day.
    made_on = [
        day
        for day in (today, today - timedelta(days=1))
        if all(db_module.interface_ts_partition_name(day + timedelta(days=offset)) in names for offset in (-34, 0, 3))
    ]
    assert made_on, sorted(names)
    assert db_module.interface_ts_partition_name(today) in names
    indexes = {
        r["indexname"] for r in await pg_raw.fetch("SELECT indexname FROM pg_indexes WHERE tablename = 'interface_ts'")
    }
    assert {"idx_interface_ts_lookup", "idx_interface_ts_sampled_at", "interface_ts_pkey"} <= indexes

    host = await _host()
    assert await db_module.create_interface_ts_batch([(host, 1, "Gi0/1", 1000, 1, 2, 5.0, 6.0, 0.5)]) == 1
    row_id = await pg_raw.fetchval("SELECT MAX(id) FROM interface_ts")
    assert await _partition_of(row_id) == db_module.interface_ts_partition_name(today)
    # A deleted host takes its samples, in every partition.
    await db_module.remove_host(host)
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM interface_ts") == 0


async def test_a_partition_created_late_takes_its_rows_from_the_default_one():
    host = await _host()
    ahead = datetime.now(UTC).date() + timedelta(days=12)
    at = datetime(ahead.year, ahead.month, ahead.day, 8, tzinfo=UTC)
    await _sample(host, at, 10.0)
    row_id = await pg_raw.fetchval("SELECT MAX(id) FROM interface_ts")
    assert await _partition_of(row_id) == db_module.INTERFACE_TS_DEFAULT_PARTITION

    assert await db_module.ensure_interface_ts_partitions(ahead, ahead) == 1
    assert await _partition_of(row_id) == db_module.interface_ts_partition_name(ahead)
    assert await db_module.ensure_interface_ts_partitions(ahead, ahead) == 0


async def test_retention_drops_whole_days_and_deletes_only_the_rest():
    host = await _host()
    now = datetime.now(UTC)
    old_day = (now - timedelta(days=40)).date()
    # A test database made on the UTC day before this test runs has a day
    # partition that is past the retention already: it goes first, so that
    # the cleanup below has the one of ``old_day`` to drop and no other.
    await db_module.drop_old_interface_ts_partitions(interface_history.detail_retention_days(), now=now)
    assert await db_module.ensure_interface_ts_partitions(old_day, old_day) == 1
    await _sample(host, datetime(old_day.year, old_day.month, old_day.day, 6, tzinfo=UTC), 1.0)
    await _sample(host, now - timedelta(days=60), 2.0)  # older than every day partition: default
    await _sample(host, now - timedelta(hours=1), 3.0)

    result = await metrics_engine.run_retention_cleanup()
    assert result["interface_ts_partitions_dropped"] == 1
    assert result["interface_ts_deleted"] == 1  # the default partition's row, one by one
    names = {p["name"] for p in await db_module.list_interface_ts_partitions()}
    assert db_module.interface_ts_partition_name(old_day) not in names
    assert [r["in_rate_bps"] for r in await pg_raw.fetch("SELECT in_rate_bps FROM interface_ts")] == [3.0]

    # The setting decides: at 7 days, the day partitions from 10 days ago go.
    state.MONITORING_CONFIG["interface_detail_retention_days"] = 7
    ten_ago = (now - timedelta(days=10)).date()
    assert db_module.interface_ts_partition_name(ten_ago) in names
    await interface_history.run_retention()
    names = {p["name"] for p in await db_module.list_interface_ts_partitions()}
    assert db_module.interface_ts_partition_name(ten_ago) not in names
    assert db_module.interface_ts_partition_name(now.date()) in names


async def test_partition_upkeep_covers_the_retention_and_the_days_ahead():
    state.MONITORING_CONFIG["interface_detail_retention_days"] = 50
    now = datetime(2026, 6, 15, 12, tzinfo=UTC)
    created = await interface_history.maintain_partitions(now)
    names = {p["name"] for p in await db_module.list_interface_ts_partitions()}
    assert created >= 54
    for day in (date(2026, 4, 26), date(2026, 6, 15), date(2026, 6, 18)):
        assert db_module.interface_ts_partition_name(day) in names
    assert db_module.interface_ts_partition_name(date(2026, 6, 19)) not in names
    assert await interface_history.maintain_partitions(now) == 0


# ── Hourly and daily tiers ───────────────────────────────────────────────────


async def test_tier_rollup_stores_average_maximum_and_p95_per_bucket():
    host = await _host()
    hour = _hour(datetime.now(UTC) - timedelta(hours=5))
    in_rates = [float(v) for v in (5, 1, 9, 3, 7, 2, 8, 4, 6, 100, 10, 11)]
    for i, value in enumerate(in_rates):
        await _sample(host, hour + timedelta(minutes=5 * i), value, out_bps=None if i % 2 else value * 2)
    # The next hour, another interface: rows of their own.
    await _sample(host, hour + timedelta(hours=1, minutes=1), 50.0, if_index=2)

    start = hour.timestamp()
    assert await db_module.rollup_interface_tier("hourly", start, start + 2 * 3600) == 2
    rows = await pg_raw.fetch("SELECT * FROM interface_ts_tiers WHERE tier = 'hourly' ORDER BY bucket_start, if_index")
    first = rows[0]
    assert first["if_index"] == 1 and first["sample_count"] == 12
    assert first["in_rate_count"] == 12
    assert first["in_rate_avg"] == pytest.approx(sum(in_rates) / 12)
    assert first["in_rate_max"] == 100.0
    assert first["in_rate_p95"] == pytest.approx(_p95(in_rates))
    outs = [v * 2 for i, v in enumerate(in_rates) if i % 2 == 0]
    assert first["out_rate_count"] == 6 and first["out_rate_p95"] == pytest.approx(_p95(outs))
    assert first["utilization_count"] == 0 and first["utilization_p95"] is None
    assert rows[1]["if_index"] == 2

    # Idempotent; the coverage only moves forward.
    assert await db_module.rollup_interface_tier("hourly", start, start + 2 * 3600) == 0
    coverage = await db_module.get_interface_tier_coverage("hourly")
    assert coverage["covered_to"] == start + 2 * 3600
    await db_module.rollup_interface_tier("hourly", start, start + 3600)
    assert (await db_module.get_interface_tier_coverage("hourly"))["covered_to"] == start + 2 * 3600
    with pytest.raises(ValueError):
        await db_module.rollup_interface_tier("weekly", start, start + 3600)


async def test_run_tier_rollup_backfills_the_kept_samples_then_follows_new_hours():
    host = await _host()
    now = datetime.now(UTC)
    two_days_ago = _hour(now - timedelta(days=2))
    for h in range(6):
        await _sample(host, two_days_ago + timedelta(hours=h, minutes=10), float(h))
    written = await interface_history.run_tier_rollup()
    assert written["hourly"] == 6
    assert written["daily"] >= 1
    hourly = (await db_module.get_interface_tier_coverage("hourly"))["covered_to"]
    assert hourly > (now - timedelta(hours=2)).timestamp()

    await _sample(host, _hour(now - timedelta(hours=1)) + timedelta(minutes=5), 42.0)
    again = await interface_history.run_tier_rollup()
    assert again["hourly"] in (0, 1)  # the last hour may still be open
    days = await pg_raw.fetch("SELECT sample_count FROM interface_ts_tiers WHERE tier = 'daily' ORDER BY bucket_start")
    assert sum(r["sample_count"] for r in days) >= 6


async def test_tiers_wait_for_the_history_move_after_an_upgrade(monkeypatch):
    async def moving(table, since=None):
        return False

    monkeypatch.setattr(interface_history, "history_complete", moving)
    assert await interface_history.run_tier_rollup() == {"hourly": 0, "daily": 0}
    assert (await db_module.get_interface_tier_coverage("hourly"))["covered_to"] is None


async def test_tier_retention_follows_its_setting():
    host = await _host()
    now = datetime.now(UTC)
    for tier, age in (("hourly", 70), ("hourly", 10), ("daily", 500), ("daily", 10)):
        await pg_raw.execute(
            "INSERT INTO interface_ts_tiers (tier, host_id, if_index, bucket_start, sample_count) VALUES ($1, $2, 1, $3, 1)",
            tier,
            host,
            now - timedelta(days=age),
        )
    result = await interface_history.run_retention()
    assert result["interface_hourly_deleted"] == 1 and result["interface_daily_deleted"] == 1
    state.MONITORING_CONFIG["interface_hourly_retention_days"] = 7
    assert (await interface_history.run_retention())["interface_hourly_deleted"] == 1


def test_settings_have_bounds_and_defaults_near_todays_disk_use():
    cfg = state._sanitize_monitoring_config({})
    assert cfg["interface_detail_retention_days"] == 35
    assert cfg["interface_hourly_retention_days"] == 60
    assert cfg["interface_daily_retention_days"] == 400
    clamped = state._sanitize_monitoring_config(
        {
            "interface_detail_retention_days": 1,
            "interface_hourly_retention_days": 99999,
            "interface_daily_retention_days": "45",
        }
    )
    assert clamped["interface_detail_retention_days"] == 7
    assert clamped["interface_hourly_retention_days"] == 1095
    assert clamped["interface_daily_retention_days"] == 45
    # Rows per interface against the samples alone, polled every 5 minutes:
    # detail and its 30-minute rollups as before, the tiers about a sixth more.
    before = 35 * 288 + 35 * 48
    after = before + cfg["interface_hourly_retention_days"] * 24 + cfg["interface_daily_retention_days"]
    assert after / before < 1.2
    assert metrics_engine.INTERFACE_TS_RETENTION_DAYS == 35


# ── The migration on a seeded table ──────────────────────────────────────────

# interface_ts as the previous build has it (migration 0144's table).
_PLAIN_DDL = (
    "DROP TABLE interface_ts",
    "DROP SEQUENCE IF EXISTS interface_ts_id_seq",
    """CREATE TABLE interface_ts (
        id BIGSERIAL PRIMARY KEY, host_id INTEGER NOT NULL, if_index INTEGER NOT NULL,
        if_name TEXT NOT NULL DEFAULT '', if_speed_mbps INTEGER DEFAULT 0,
        in_octets BIGINT DEFAULT 0, out_octets BIGINT DEFAULT 0,
        in_rate_bps DOUBLE PRECISION DEFAULT NULL, out_rate_bps DOUBLE PRECISION DEFAULT NULL,
        utilization_pct DOUBLE PRECISION DEFAULT NULL, sampled_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""",
    "ALTER TABLE interface_ts ADD CONSTRAINT fk_interface_ts_host_id_hosts "
    "FOREIGN KEY (host_id) REFERENCES hosts(id) ON DELETE CASCADE",
    "CREATE INDEX idx_interface_ts_lookup ON interface_ts (host_id, if_index, sampled_at)",
    "CREATE INDEX idx_interface_ts_sampled_at ON interface_ts (sampled_at)",
)


async def _make_plain() -> None:
    for stmt in _PLAIN_DDL:
        await pg_raw.execute(stmt)


async def _migrate() -> None:
    db = await db_module.get_db()
    try:
        await migration.up(db)
    finally:
        await db.close()


async def _seed_plain(host: int, now: datetime) -> dict[int, datetime]:
    """Rows of the last days and one past retention; ids handed out to 100."""
    kept = {}
    for i, age in zip(
        (10, 20, 30, 40), (timedelta(hours=1), timedelta(days=1), timedelta(days=20), timedelta(days=34)), strict=True
    ):
        at = (now - age).replace(microsecond=0)
        await pg_raw.execute(
            "INSERT INTO interface_ts (id, host_id, if_index, in_rate_bps, sampled_at) VALUES ($1, $2, 1, $3, $4)",
            i,
            host,
            float(i),
            at,
        )
        kept[i] = at
    await pg_raw.execute(
        "INSERT INTO interface_ts (id, host_id, if_index, sampled_at) VALUES (50, $1, 1, $2)",
        host,
        now - timedelta(days=40),
    )
    await pg_raw.execute("SELECT setval('interface_ts_id_seq', 100)")
    return kept


async def test_migration_swaps_a_seeded_table_and_the_move_brings_its_rows_back():
    host = await _host()
    now = datetime.now(UTC)
    await _make_plain()
    kept = await _seed_plain(host, now)

    await _migrate()
    assert await pg_raw.fetchval("SELECT relkind::text FROM pg_class WHERE relname = 'interface_ts'") == "p"
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM interface_ts_pre0144") == 5
    assert await db_module.get_sample_move_swapped_at("interface_ts") is not None
    assert not await sample_history.history_complete("interface_ts")
    # The old table kept its key, lost its other indexes, and its names
    # no longer collide with the new table's.
    old_indexes = {
        r["indexname"]
        for r in await pg_raw.fetch("SELECT indexname FROM pg_indexes WHERE tablename = 'interface_ts_pre0144'")
    }
    assert old_indexes == {"interface_ts_pre0144_pkey"}
    # New rows sort after every old id.
    assert await db_module.create_interface_ts_batch([(host, 1, "Gi0/1", 1000, 0, 0, 1.0, 1.0, 0.1)]) == 1
    assert await pg_raw.fetchval("SELECT MAX(id) FROM interface_ts") > 100

    totals = await sample_history.move_sample_history()
    assert totals["interface_ts"]["moved"] == 4
    assert not await pg_raw.fetchval("SELECT to_regclass('interface_ts_pre0144') IS NOT NULL")
    rows = {
        r["id"]: r
        for r in await pg_raw.fetch(
            "SELECT id, sampled_at, tableoid::regclass::text AS part FROM interface_ts WHERE id < 100"
        )
    }
    assert set(rows) == set(kept)
    for row_id, at in kept.items():
        assert rows[row_id]["sampled_at"] == at
        assert rows[row_id]["part"] == db_module.interface_ts_partition_name(at.date())
    assert await sample_history.history_complete("interface_ts")

    # A second run changes nothing.
    await _migrate()
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM interface_ts") == 5


async def test_migration_of_an_empty_table_drops_it_without_a_move():
    await _make_plain()
    await _migrate()
    assert await pg_raw.fetchval("SELECT relkind::text FROM pg_class WHERE relname = 'interface_ts'") == "p"
    assert not await pg_raw.fetchval("SELECT to_regclass('interface_ts_pre0144') IS NOT NULL")
    assert await sample_history.history_complete("interface_ts")


async def test_migration_queues_rows_behind_a_0144_move_still_running():
    host = await _host()
    now = datetime.now(UTC)
    await _make_plain()
    await _seed_plain(host, now)
    # The 0144 old table, TEXT times, one row left to move.
    await pg_raw.execute(
        """CREATE TABLE interface_ts_pre0144 (
            id SERIAL PRIMARY KEY, host_id INTEGER NOT NULL, if_index INTEGER NOT NULL,
            if_name TEXT NOT NULL DEFAULT '', if_speed_mbps INTEGER DEFAULT 0,
            in_octets BIGINT DEFAULT 0, out_octets BIGINT DEFAULT 0,
            in_rate_bps DOUBLE PRECISION DEFAULT NULL, out_rate_bps DOUBLE PRECISION DEFAULT NULL,
            utilization_pct DOUBLE PRECISION DEFAULT NULL, sampled_at TEXT NOT NULL DEFAULT NOW())"""
    )
    await pg_raw.execute("COMMENT ON TABLE interface_ts_pre0144 IS 'plexus-0144 swapped_at=2026-01-01 00:00:00+00'")
    await pg_raw.execute(
        "INSERT INTO interface_ts_pre0144 (id, host_id, if_index, in_rate_bps, sampled_at) VALUES (5, $1, 1, 5, $2)",
        host,
        (now - timedelta(days=2)).strftime(FMT),
    )

    await _migrate()
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM interface_ts_pre0144") == 6
    swapped = await db_module.get_sample_move_swapped_at("interface_ts")
    assert not swapped.startswith("2026-01-01")
    totals = await sample_history.move_sample_history()
    assert totals["interface_ts"]["moved"] == 5
    assert sorted(r["id"] for r in await pg_raw.fetch("SELECT id FROM interface_ts")) == [5, 10, 20, 30, 40]
    assert await pg_raw.fetchval("SELECT last_value FROM interface_ts_id_seq") >= 100


# ── The API ──────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


def test_interface_api_reads_the_tiers_with_a_p95(admin):
    resp = admin.post("/api/inventory", json={"name": "tier-api"})
    assert resp.status_code == 201, resp.text
    gid = int(resp.json()["id"])
    resp = admin.post(f"/api/inventory/{gid}/hosts", json={"hostname": "tier-api-sw", "ip_address": "192.0.2.41"})
    assert resp.status_code == 201, resp.text
    host = int(resp.json()["id"])

    now = datetime.now(UTC)
    rates = [float(v) for v in range(1, 21)]

    async def seed() -> None:
        for i, value in enumerate(rates):
            await _sample(host, now - timedelta(minutes=3 * (i + 1)), value, out_bps=value)
        for d, avg in enumerate((10.0, 20.0, 30.0)):
            await pg_raw.execute(
                "INSERT INTO interface_ts_tiers (tier, host_id, if_index, bucket_start, sample_count, in_rate_count,"
                " in_rate_avg, in_rate_max, in_rate_p95, out_rate_count, out_rate_avg) VALUES"
                " ('daily', $1, 1, $2, 288, 288, $3, $4, $5, 288, $3)",
                host,
                datetime(now.year, now.month, now.day, tzinfo=UTC) - timedelta(days=d + 1),
                avg,
                avg * 3,
                avg * 2,
            )

    asyncio.run(seed())

    raw = admin.get(f"/api/metrics/interfaces/{host}?range=6h")
    assert raw.status_code == 200, raw.text
    body = raw.json()
    assert body["tier"] == "detail" and body["p95_basis"] == "samples"
    assert body["p95"][0]["if_index"] == 1
    assert body["p95"][0]["in_rate_bps"] == pytest.approx(_p95(rates))

    year = admin.get(f"/api/metrics/interfaces/{host}?range=365d")
    assert year.status_code == 200, year.text
    body = year.json()
    assert body["tier"] == "daily" and body["bucket_seconds"] == 86400 and body["latest"] == []
    assert [p["in_rate_bps"] for p in body["data"]] == [30.0, 20.0, 10.0]
    assert [p["in_rate_p95"] for p in body["data"]] == [60.0, 40.0, 20.0]
    assert body["p95"][0]["in_rate_bps"] == pytest.approx(_p95([10.0, 20.0, 30.0]))

    assert admin.get(f"/api/metrics/interfaces/{host}?range=90d").json()["tier"] == "hourly"
    assert admin.get(f"/api/metrics/interfaces/{host}?range=bogus").json()["range"] == "6h"

    saved = admin.put(
        "/api/admin/monitoring",
        json={**admin.get("/api/admin/monitoring").json(), "interface_hourly_retention_days": 90},
    )
    assert saved.status_code == 200, saved.text
    assert admin.get("/api/admin/monitoring").json()["interface_hourly_retention_days"] == 90


# ── Interface capacity estimates (Monitoring > Capacity) ─────────────────────


async def _daily_utilization(host_id: int, if_index: int, values: list[float], name: str = "Gi0/1") -> None:
    """Daily tier rows of utilization for the last ``len(values)`` days, oldest first."""
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    for back, value in enumerate(reversed(values)):
        await pg_raw.execute(
            "INSERT INTO interface_ts_tiers (tier, host_id, if_index, bucket_start, if_name, if_speed_mbps,"
            " sample_count, utilization_count, utilization_avg, utilization_max, utilization_p95)"
            " VALUES ('daily', $1, $2, $3, $4, 1000, 288, 288, $5, $6, $7)",
            host_id,
            if_index,
            today - timedelta(days=back + 1),
            name,
            value / 2,
            value + 10,
            value,
        )


async def test_utilization_trends_fit_a_line_per_interface_in_the_database():
    host = await _host()
    await _daily_utilization(host, 1, [40.0, 41.0, 42.0, 43.0])
    await _daily_utilization(host, 2, [50.0], name="Gi0/2")  # one day: no line
    start = (datetime.now(UTC) - timedelta(days=30)).strftime(FMT)

    (row,) = await db_module.interface_utilization_trends(start)
    assert (row["host_id"], row["if_index"], row["if_name"], row["days"]) == (host, 1, "Gi0/1", 4)
    assert row["slope"] == pytest.approx(1.0)
    assert (row["latest"], row["peak"], row["hostname"]) == (43.0, 43.0, "tier-sw.example.com")

    (avg,) = await db_module.interface_utilization_trends(start, stat="avg")
    assert avg["slope"] == pytest.approx(0.5)
    assert await db_module.interface_utilization_trends(start, host_ids=[host + 1000]) == []
    with pytest.raises(ValueError):
        await db_module.interface_utilization_trends(start, stat="utilization_p95; --")


def test_an_estimate_dates_a_rising_interface_and_drops_a_falling_one():
    now = datetime(2026, 12, 1, tzinfo=UTC)
    today = now.timestamp() / 86400
    trend = {
        "host_id": 3,
        "hostname": "edge-sw",
        "if_index": 7,
        "if_name": "Gi0/7",
        "if_speed_mbps": 1000,
        "days": 30,
        "latest": 59.5,
        "latest_day": "2026-11-30",
        "peak": 61.0,
    }

    rising = metrics_engine.interface_capacity_estimate({**trend, "slope": 0.5, "intercept": 60 - 0.5 * today}, 80, now)
    assert rising is not None
    assert (rising["current_value"], rising["days_until"], rising["date"], rising["reached"]) == (
        60.0,
        40,
        "2027-01-10",
        False,
    )

    over = metrics_engine.interface_capacity_estimate({**trend, "slope": -0.1, "intercept": 85 + 0.1 * today}, 80, now)
    assert over is not None and (over["reached"], over["days_until"], over["date"]) == (True, 0, "2026-12-01")

    assert metrics_engine.interface_capacity_estimate({**trend, "slope": 0.0, "intercept": 60.0}, 80, now) is None
    assert (
        metrics_engine.interface_capacity_estimate({**trend, "slope": -0.2, "intercept": 60 + 0.2 * today}, 80, now)
        is None
    )

    far = metrics_engine.interface_capacity_estimate({**trend, "slope": 1e-9, "intercept": 10 - 1e-9 * today}, 80, now)
    assert far is not None and (far["days_until"], far["date"]) == (None, None)


def test_interface_capacity_api_lists_the_soonest_first_within_the_callers_scope(admin):
    groups = []
    for name in ("cap-east", "cap-west"):
        resp = admin.post("/api/inventory", json={"name": name})
        assert resp.status_code == 201, resp.text
        groups.append(int(resp.json()["id"]))
    hosts = []
    for gid, (name, address) in zip(
        groups, (("cap-east-sw", "192.0.2.51"), ("cap-west-sw", "192.0.2.52")), strict=True
    ):
        resp = admin.post(f"/api/inventory/{gid}/hosts", json={"hostname": name, "ip_address": address})
        assert resp.status_code == 201, resp.text
        hosts.append(int(resp.json()["id"]))
    east, west = hosts

    async def seed() -> None:
        await _daily_utilization(east, 1, [50.0 + d for d in range(10)])  # 59% now, +1/day
        await _daily_utilization(east, 2, [30.0 - d for d in range(10)], name="Gi0/2")  # falling
        await _daily_utilization(west, 1, [60.0 + 1.5 * d for d in range(10)])  # 73.5% yesterday, +1.5/day
        await _daily_utilization(west, 3, [90.0] * 5 + [91.0] * 5, name="Gi0/3")  # over already

    asyncio.run(seed())

    resp = admin.get("/api/metrics/interface-capacity?range=30d&threshold=80")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["fitted"], body["count"], body["truncated"], body["stat"]) == (4, 3, False, "p95")
    order = [(i["host_id"], i["if_name"], i["reached"]) for i in body["interfaces"]]
    assert order == [(west, "Gi0/3", True), (west, "Gi0/1", False), (east, "Gi0/1", False)]
    west_up, east_up = body["interfaces"][1], body["interfaces"][2]
    assert west_up["slope_per_day"] == pytest.approx(1.5) and 2 <= west_up["days_until"] <= 4
    assert east_up["slope_per_day"] == pytest.approx(1.0) and 19 <= east_up["days_until"] <= 21
    assert east_up["hostname"] == "cap-east-sw" and east_up["if_speed_mbps"] == 1000

    one = admin.get("/api/metrics/interface-capacity?range=30d&limit=1").json()
    assert one["count"] == 3 and one["truncated"] is True and len(one["interfaces"]) == 1
    grouped = admin.get(f"/api/metrics/interface-capacity?range=30d&group={groups[0]}").json()
    assert {i["host_id"] for i in grouped["interfaces"]} == {east}

    assert admin.get("/api/metrics/interface-capacity?range=7d").status_code == 400
    assert admin.get("/api/metrics/interface-capacity?stat=median").status_code == 400

    access = admin.post(
        "/api/admin/access-groups",
        json={
            "name": "cap east viewers",
            "feature_keys": ["monitoring"],
            "object_scope": "groups",
            "inventory_scopes": [{"inventory_group_id": groups[0], "can_write": False}],
        },
    )
    assert access.status_code == 201, access.text
    user = {"username": "cap-viewer", "password": "password123", "group_ids": [access.json()["id"]]}
    assert admin.post("/api/admin/users", json=user).status_code == 201
    viewer = TestClient(app_module.app, raise_server_exceptions=False)
    assert viewer.post("/api/auth/login", json={"username": "cap-viewer", "password": "password123"}).status_code == 200
    seen = viewer.get("/api/metrics/interface-capacity?range=30d")
    assert seen.status_code == 200, seen.text
    assert {i["host_id"] for i in seen.json()["interfaces"]} == {east}
