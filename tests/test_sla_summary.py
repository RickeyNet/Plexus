"""Tests for get_sla_summary jitter computation (raw polls and SLA rollups).

The per-host jitter was previously computed with one extra query per host (an
N+1 that issued 500 queries for a 500-host summary). It is now folded into the
main GROUP BY via AVG(response_time_ms^2). This verifies the folded stddev
matches the population standard deviation of the sampled response times.
"""

from __future__ import annotations

import asyncio

import pytest
import routes.database as db_module


@pytest.fixture
def sla_db(monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-sla")
    asyncio.run(db_module.init_db())


async def _seed_host_with_polls(hostname: str, rts: list[float]) -> int:
    db = await db_module.get_db()
    try:
        await db.execute("INSERT OR IGNORE INTO inventory_groups (name) VALUES ('sla')")
        cur = await db.execute("SELECT id FROM inventory_groups WHERE name='sla'")
        gid = int((await cur.fetchone())[0])
        cur = await db.execute(
            "INSERT INTO hosts (group_id, hostname, ip_address) VALUES (?, ?, '10.0.0.1')",
            (gid, hostname),
        )
        host_id = int(cur.lastrowid)
        for rt in rts:
            await db.execute(
                "INSERT INTO monitoring_polls (host_id, poll_status, response_time_ms, "
                "packet_loss_pct, polled_at) VALUES (?, 'ok', ?, 0, datetime('now'))",
                (host_id, rt),
            )
        await db.commit()
        return host_id
    finally:
        await db.close()


def _population_stddev(values: list[float]) -> float:
    mean = sum(values) / len(values)
    variance = sum((v - mean) ** 2 for v in values) / len(values)
    return variance**0.5


def test_jitter_matches_population_stddev(sla_db):
    async def _go():
        rts = [10.0, 20.0, 30.0, 40.0, 50.0]
        await _seed_host_with_polls("sw-jitter", rts)
        summary = await db_module.get_sla_summary()
        host = next(h for h in summary["hosts"] if h["hostname"] == "sw-jitter")
        expected = round(_population_stddev(rts), 2)
        assert host["jitter_ms"] == pytest.approx(expected, abs=0.05)

    asyncio.run(_go())


def test_jitter_zero_for_constant_latency(sla_db):
    async def _go():
        await _seed_host_with_polls("sw-flat", [25.0, 25.0, 25.0])
        summary = await db_module.get_sla_summary()
        host = next(h for h in summary["hosts"] if h["hostname"] == "sw-flat")
        assert host["jitter_ms"] == 0.0

    asyncio.run(_go())


def test_jitter_none_when_no_latency_samples(sla_db):
    async def _go():
        db = await db_module.get_db()
        try:
            await db.execute("INSERT OR IGNORE INTO inventory_groups (name) VALUES ('sla')")
            cur = await db.execute("SELECT id FROM inventory_groups WHERE name='sla'")
            gid = int((await cur.fetchone())[0])
            cur = await db.execute(
                "INSERT INTO hosts (group_id, hostname, ip_address) VALUES (?, 'sw-null', '10.0.0.2')",
                (gid,),
            )
            hid = int(cur.lastrowid)
            # A poll with NULL response_time_ms (device unreachable).
            await db.execute(
                "INSERT INTO monitoring_polls (host_id, poll_status, response_time_ms, polled_at) "
                "VALUES (?, 'error', NULL, datetime('now'))",
                (hid,),
            )
            await db.commit()
        finally:
            await db.close()
        summary = await db_module.get_sla_summary()
        host = next(h for h in summary["hosts"] if h["hostname"] == "sw-null")
        assert host["jitter_ms"] is None

    asyncio.run(_go())


def test_jitter_recombined_from_rollups_matches_population_stddev(sla_db):
    """Jitter over a window read partly from hourly/daily rollups (sum and sum
    of squares) and partly from raw polls equals the stddev of all samples."""

    async def _go():
        from datetime import UTC, datetime, timedelta

        host_id = await _seed_host_with_polls("sw-rolled", [12.0, 18.0])  # current hour: raw
        old = (datetime.now(UTC) - timedelta(days=5)).strftime("%Y-%m-%d 08:15:00")
        db = await db_module.get_db()
        try:
            for rt in (5.0, 45.0, 30.0):
                await db.execute(
                    "INSERT INTO monitoring_polls (host_id, poll_status, response_time_ms, packet_loss_pct, "
                    "polled_at) VALUES (?, 'ok', ?, 0, ?)",
                    (host_id, rt, old),
                )
            await db.commit()
        finally:
            await db.close()

        await db_module.rollup_sla_metrics()
        summary = await db_module.get_sla_summary(days=30)
        host = next(h for h in summary["hosts"] if h["hostname"] == "sw-rolled")
        expected = round(_population_stddev([12.0, 18.0, 5.0, 45.0, 30.0]), 2)
        assert host["jitter_ms"] == pytest.approx(expected, abs=0.01)
        assert host["total_polls"] == 5
        assert host["avg_latency_ms"] == pytest.approx(22.0)

    asyncio.run(_go())


def test_summary_compliance_fields_are_additive(sla_db):
    async def _go():
        await _seed_host_with_polls("sw-plain", [10.0])
        summary = await db_module.get_sla_summary()
        assert summary["compliance"] == {
            "met": 0,
            "warn": 0,
            "breach": 0,
            "no_data": 0,
            "hosts": 0,
            "evaluated_at": None,
        }
        host = next(h for h in summary["hosts"] if h["hostname"] == "sw-plain")
        assert host["sla_status"] is None
        assert {"uptime_pct", "avg_latency_ms", "jitter_ms", "avg_packet_loss_pct", "total_polls"} <= set(host)

    asyncio.run(_go())


def test_mttr_runs_to_the_clear_time_and_mtta_to_the_operator_ack(sla_db):
    """MTTR: alert to clear (an operator acknowledgement closes only an
    alert no source clears); MTTA: alert to an operator's acknowledgement,
    never an automatic resolve. A held alert counts for MTTA only."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC).replace(microsecond=0)

    def ts(minutes_ago: int | None) -> str | None:
        return None if minutes_ago is None else (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")

    async def _go():
        host_id = await _seed_host_with_polls("sw-mttr", [10.0])
        rows = [
            # created, acknowledged, by, acknowledged_at, cleared_at, auto_clear
            (60, 1, "operator", 50, 20, 1),  # acked after 10, cleared after 40
            (30, 1, "auto-resolved", 10, 10, 0),  # cleared after 20, never acked
            (40, 1, "operator", 25, None, 1),  # held: acked after 15, still going on
            (90, 1, "operator", 60, None, 0),  # closed by the ack after 30
            (5, 0, None, None, None, 0),  # open
        ]
        db = await db_module.get_db()
        try:
            for i, (created, acked, by, acked_at, cleared, auto_clear) in enumerate(rows):
                await db.execute(
                    "INSERT INTO monitoring_alerts (host_id, alert_type, metric, message, dedup_key, created_at, "
                    "acknowledged, acknowledged_by, acknowledged_at, cleared_at, auto_clear) "
                    "VALUES (?, 'threshold', 'cpu', 'x', ?, ?, ?, ?, ?, ?, ?)",
                    (host_id, f"mttr:{i}", ts(created), acked, by or "", ts(acked_at), ts(cleared), auto_clear),
                )
            await db.commit()
        finally:
            await db.close()
        summary = await db_module.get_sla_summary()
        assert summary["mttr_minutes"] == pytest.approx(30.0)  # (40 + 20 + 30) / 3
        assert summary["mtta_minutes"] == pytest.approx(55 / 3, abs=0.1)  # (10 + 15 + 30) / 3
        assert summary["resolved_alerts"] == 3 and summary["total_alerts"] == 5
        detail = await db_module.get_sla_host_detail(host_id)
        assert detail["mttr_minutes"] == pytest.approx(30.0)
        assert detail["mtta_minutes"] == pytest.approx(55 / 3, abs=0.1)
        assert detail["resolved_alerts"] == 3 and detail["total_alerts"] == 5

    asyncio.run(_go())
