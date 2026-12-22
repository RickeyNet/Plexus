"""95th percentile billing reads the circuit's own interface, from the rows
the poll writes.

A circuit names its interface by ``host_id`` and ``if_index``. The poll
stores one ``interface_ts`` row per interface with the in/out rates in bit/s
(``metrics_engine.store_interface_ts_from_poll``), and billing bills from
those rows. A host with ifIndex 1 and 10 to 19 must not bill ifIndex 1 from
the others.
"""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db
from netcontrol.routes import metrics_engine
from netcontrol.routes.billing import calculate_95th_percentile, generate_billing_for_circuit
from routes.db.metrics import _nearest_rank_p95_sql

import pg_raw

INTERVAL = 300
T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
# Per-interface traffic in octets per poll interval; 1, 10 and 11 differ.
OCTETS_PER_INTERVAL = {1: (375_000, 187_500), 10: (3_750_000, 1_875_000), 11: (37_500_000, 18_750_000)}
WHOLE_RANGE = ("2000-01-01T00:00:00", "2999-01-01T00:00:00")


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%d %H:%M:%S")


class _Clock:
    """Pins ``metrics_engine``'s clock, so the poll's rates are exact."""

    def __init__(self, monkeypatch):
        self.now = T0
        clock = self

        class _Pinned(datetime):
            @classmethod
            def now(cls, tz=None):  # noqa: ARG003 - same signature as datetime.now
                return clock.now

        monkeypatch.setattr(metrics_engine, "datetime", _Pinned)


async def _host(name: str, address: str) -> int:
    groups = {g["name"]: g["id"] for g in await db.get_all_groups()}
    group_id = groups.get("billing-match") or await db.create_group("billing-match")
    return await db.add_host(group_id, name, address, "cisco_ios")


def _if_details(k: int) -> list[dict]:
    """Poll ``k``'s interface counters."""
    details = []
    for if_index, (in_step, out_step) in OCTETS_PER_INTERVAL.items():
        details.append(
            {
                "if_index": if_index,
                "name": f"GigabitEthernet0/{if_index}",
                "status": "up",
                "speed_mbps": 10_000,
                "in_octets": in_step * k,
                "out_octets": out_step * k,
                # A poll reads every counter; one it did not read is None.
                "in_errors": 0,
                "out_errors": 0,
                "in_discards": 0,
                "out_discards": 0,
            }
        )
    return details


async def _poll(monkeypatch, host_id: int, polls: int) -> None:
    """Run ``polls`` polls through the poll's interface writers on a 300 s
    cadence."""
    clock = _Clock(monkeypatch)
    for k in range(polls):
        clock.now = T0 + timedelta(seconds=INTERVAL * k)
        details = _if_details(k)
        await metrics_engine.store_interface_ts_from_poll(host_id, details)
        await metrics_engine.store_interface_error_metrics_from_poll(host_id, details)
        # The counter state carries this poll's time and the previous one,
        # as a real cadence leaves it.
        now, before = _stamp(clock.now), _stamp(clock.now - timedelta(seconds=INTERVAL))
        for table in ("interface_stats", "interface_error_stats"):
            await pg_raw.execute(
                f"UPDATE {table} SET polled_at = $1, "  # noqa: S608 - fixed table names
                "prev_polled_at = CASE WHEN prev_polled_at IS NULL THEN NULL ELSE $2 END WHERE host_id = $3",
                now,
                before,
                host_id,
            )


async def _circuit(host_id: int, if_index: int) -> dict:
    return await db.create_billing_circuit(name=f"circuit-{if_index}", host_id=host_id, if_index=if_index)


async def test_a_circuit_on_ifindex_1_bills_interface_1_only(monkeypatch):
    await db.init_db()
    host_id = await _host("edge-billing-1", "192.0.2.31")
    await _poll(monkeypatch, host_id, polls=6)

    # Five intervals per interface (the first poll has no previous counters).
    for if_index, (in_step, out_step) in OCTETS_PER_INTERVAL.items():
        period = await generate_billing_for_circuit(await _circuit(host_id, if_index), *WHOLE_RANGE)
        assert period["total_samples"] == 5
        assert period["p95_in_bps"] == pytest.approx(in_step * 8 / INTERVAL)
        assert period["p95_out_bps"] == pytest.approx(out_step * 8 / INTERVAL)
        assert period["max_in_bps"] == pytest.approx(in_step * 8 / INTERVAL)

        # The usage graph reads the same interface.
        samples = await db.get_billing_samples_for_period(host_id, if_index, *WHOLE_RANGE)
        assert len(samples) == 5
        assert [s["in_rate_bps"] for s in samples] == pytest.approx([in_step * 8 / INTERVAL] * 5)


async def test_the_poll_writes_interface_rates_to_interface_ts_and_no_octet_series(monkeypatch):
    """Billing has one source of 5-minute rates: ``interface_ts``. The poll
    writes no ``if_in_octets`` / ``if_out_octets`` samples, so no rollup of
    them exists to bill from."""
    await db.init_db()
    host_id = await _host("edge-billing-2", "192.0.2.32")
    await _poll(monkeypatch, host_id, polls=4)
    names = {
        r["metric_name"]
        for r in await pg_raw.fetch("SELECT DISTINCT metric_name FROM metric_samples WHERE host_id = $1", host_id)
    }
    await db.rollup_metric_samples(sorted(names), "hourly", "2000-01-01 00:00:00", "2999-01-01 00:00:00")
    rolled = {
        r["metric_name"]
        for r in await pg_raw.fetch("SELECT DISTINCT metric_name FROM metric_rollups WHERE host_id = $1", host_id)
    }
    assert not {"if_in_octets", "if_out_octets"} & (names | rolled)
    ifts = await pg_raw.fetch(
        "SELECT if_index, COUNT(in_rate_bps) AS n FROM interface_ts WHERE host_id = $1 GROUP BY if_index",
        host_id,
    )
    assert {r["if_index"]: r["n"] for r in ifts} == {1: 3, 10: 3, 11: 3}
    # The error-rate series carry the interface as an integer ``if_index``
    # label; nothing in billing parses them.
    labels = {
        r["labels_json"]
        for r in await pg_raw.fetch(
            "SELECT DISTINCT labels_json FROM metric_samples WHERE host_id = $1 AND metric_name = 'if_in_errors_rate'",
            host_id,
        )
    }
    assert {json.loads(lbl)["if_index"] for lbl in labels} == {1, 10, 11}


async def test_ifindex_1_ignores_ifindex_10_to_19_and_octet_rollups():
    await db.init_db()
    host_id = await _host("edge-billing-3", "192.0.2.33")
    # Two samples on ifIndex 1, three on each of 10 to 19, all with larger rates.
    rows = [(host_id, 1, "GigabitEthernet0/1", 1000, 0, 0, rate, rate, None) for rate in (100.0, 200.0)]
    for if_index in range(10, 20):
        rows += [(host_id, if_index, f"GigabitEthernet0/{if_index}", 1000, 0, 0, 1e9, 1e9, None)] * 3
    await db.create_interface_ts_batch(rows)
    # Rollup rows that a text match on '"if_index": 1' would pick up.
    for if_index in (1, 10, 11):
        await pg_raw.execute(
            "INSERT INTO metric_rollups (host_id, metric_name, labels_json, time_window, period_start, period_end,"
            " val_min, val_avg, val_max, val_p95, sample_count)"
            " VALUES ($1, 'if_in_octets', $2, 'hourly', '2026-03-02 08:00:00', '2026-03-02 09:00:00', 5e9, 5e9, 5e9,"
            " 5e9, 12)",
            host_id,
            json.dumps({"if_index": if_index, "if_name": f"GigabitEthernet0/{if_index}"}),
        )
    period = await generate_billing_for_circuit(await _circuit(host_id, 1), *WHOLE_RANGE)
    assert period["total_samples"] == 2
    assert (period["p95_in_bps"], period["max_in_bps"], period["avg_in_bps"]) == (200.0, 200.0, 150.0)


async def test_python_and_sql_nearest_rank_p95_agree():
    rng = random.Random(95)
    for n in [*range(1, 61), 99, 100, 101, 288, 8640, 8929]:
        values = [round(rng.uniform(0, 1e9), 3) for _ in range(n)]
        if n % 7 == 0:
            values[: n // 2] = [values[0]] * (n // 2)  # ties
        sql = f"SELECT {_nearest_rank_p95_sql('v')} FROM unnest($1::double precision[]) AS t(v)"  # nosec B608 - fixed column name
        from_sql = await pg_raw.fetchval(sql, values)
        assert calculate_95th_percentile(values) == round(from_sql, 2), n
