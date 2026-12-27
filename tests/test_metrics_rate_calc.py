"""Regression tests for interface rate calculation.

The rate math parsed ``polled_at`` (a naive UTC string written by SQLite
``datetime('now')``) and subtracted it from an *aware* ``datetime.now(UTC)``.
That raises ``TypeError``, which a broad ``except (ValueError, TypeError)``
swallowed at DEBUG — so every interface rate silently stayed NULL and the
bandwidth dashboard was permanently empty. ``_parse_db_time`` normalizes the
stored timestamp to aware UTC; ``_counter_delta`` is width-aware so a counter
reset no longer fabricates a spike.

Interface counters are never invented: a counter the walk did not return
gives no rate and leaves the stored counter, a drop on a 64-bit counter is a
reset, the monitoring poll and topology discovery never share a baseline
(``counter_source``), and a rate runs from read time to read time.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db_module
from netcontrol import remote_poller_protocol
from netcontrol.routes import monitoring
from netcontrol.routes.metrics_engine import (
    POLL_COUNTER_SOURCE,
    TOPOLOGY_32_COUNTER_SOURCE,
    TOPOLOGY_HC_COUNTER_SOURCE,
    _counter_delta,
    _parse_db_time,
    compute_interface_rates,
    db_time_text,
    poll_read_time,
    store_interface_error_metrics_from_poll,
    store_interface_ts_from_poll,
)


@pytest.fixture
def rate_db(monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-metrics-rate")
    asyncio.run(db_module.init_db())


def test_parse_db_time_naive_string_is_aware():
    """A naive DB timestamp parses to an aware UTC datetime that can be
    subtracted from datetime.now(UTC) without TypeError."""
    parsed = _parse_db_time("2020-01-01 00:00:00")
    assert parsed is not None
    assert parsed.tzinfo is not None
    # The exact operation the old code failed on:
    delta = (datetime.now(UTC) - parsed).total_seconds()
    assert delta > 0


def test_parse_db_time_handles_empty_and_bad():
    assert _parse_db_time("") is None
    assert _parse_db_time(None) is None
    assert _parse_db_time("not-a-date") is None


def test_counter_delta_normal():
    assert _counter_delta(100, 500) == 400


def test_counter_delta_32bit_wrap():
    # Both samples < 2**32 and cur < prev → treat as a 32-bit wrap.
    assert _counter_delta(2**32 - 10, 5) == 15


def test_counter_delta_64bit_reset_is_none():
    # A negative delta on 64-bit-range samples is a reset, not a wrap.
    assert _counter_delta(5_000_000_000, 1_000_000) is None


async def _seed_prev_stat(
    host_id: int,
    if_index: int,
    polled_at: str,
    in_octets: int,
    out_octets: int,
    source: str = POLL_COUNTER_SOURCE,
) -> None:
    db = await db_module.get_db()
    try:
        await db.execute(
            """INSERT INTO interface_stats
               (host_id, if_index, if_name, if_speed_mbps, in_octets, out_octets, polled_at, counter_source)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (host_id, if_index, "Gi0/1", 1000, in_octets, out_octets, polled_at, source),
        )
        await db.commit()
    finally:
        await db.close()


async def _add_host(hostname: str) -> int:
    db = await db_module.get_db()
    try:
        await db.execute("INSERT OR IGNORE INTO inventory_groups (name) VALUES ('rate')")
        cur = await db.execute("SELECT id FROM inventory_groups WHERE name='rate'")
        gid = int((await cur.fetchone())[0])
        cur2 = await db.execute(
            "INSERT INTO hosts (group_id, hostname, ip_address) VALUES (?, ?, '10.0.0.1')",
            (gid, hostname),
        )
        await db.commit()
        return int(cur2.lastrowid)
    finally:
        await db.close()


def test_rates_are_computed_from_naive_prev_timestamp(rate_db):
    """End-to-end guard: a prev interface_stats row with a naive polled_at must
    yield a non-NULL rate (the old code produced NULL for every interface)."""

    async def _go():
        host_id = await _add_host("rate-host")
        # Prev counters an hour ago; a naive timestamp exactly like datetime('now').
        await _seed_prev_stat(host_id, 1, "2020-01-01 00:00:00", 1_000, 2_000)
        stored = await store_interface_ts_from_poll(
            host_id,
            [{"if_index": 1, "name": "Gi0/1", "speed_mbps": 1000, "in_octets": 1_000_000, "out_octets": 2_000_000}],
        )
        assert stored == 1
        rows = await db_module.query_interface_ts(host_id, if_index=1)
        assert rows, "expected an interface_ts row"
        assert rows[0]["in_rate_bps"] is not None
        assert rows[0]["in_rate_bps"] > 0
        assert rows[0]["out_rate_bps"] is not None

    asyncio.run(_go())


def test_counter_reset_yields_null_rate_not_spike(rate_db):
    """A reboot (counters drop into the 64-bit range from a huge value) must
    skip the interval rather than fabricate a multi-terabit spike."""

    async def _go():
        host_id = await _add_host("reset-host")
        await _seed_prev_stat(host_id, 2, "2020-01-01 00:00:00", 5_000_000_000, 5_000_000_000)
        await store_interface_ts_from_poll(
            host_id,
            [{"if_index": 2, "name": "Gi0/2", "speed_mbps": 1000, "in_octets": 1_000_000, "out_octets": 1_000_000}],
        )
        rows = await db_module.query_interface_ts(host_id, if_index=2)
        assert rows
        assert rows[0]["in_rate_bps"] is None

    asyncio.run(_go())


def test_counter_delta_64bit_drop_is_a_reset_even_below_2_pow_32():
    """A known 64-bit counter that drops is reset, though both samples fit in
    32 bits; a known 32-bit counter that drops wrapped."""
    assert _counter_delta(1_000_000, 500, bits=64) is None
    assert _counter_delta(2**32 - 10, 5, bits=32) == 15
    assert _counter_delta(100, 500, bits=64) == 400


def _iface(if_index: int, in_octets, out_octets, **errors) -> dict:
    row = {"if_index": if_index, "name": f"Gi0/{if_index}", "speed_mbps": 1000}
    row.update(in_octets=in_octets, out_octets=out_octets)
    row.update({key: errors.get(key, 0) for key in ("in_errors", "out_errors", "in_discards", "out_discards")})
    return row


async def _stat(host_id: int, if_index: int) -> dict:
    rows = {r["if_index"]: r for r in await db_module.get_interface_stats_for_host(host_id)}
    return rows[if_index]


def test_a_64bit_drop_below_2_pow_32_gives_no_rate(rate_db):
    """The poll reads 64-bit counters: a drop is a reboot, never a 32-bit
    wrap (which would invent ~34 Gbit over the interval)."""

    async def _go():
        host_id = await _add_host("drop-host")
        read = datetime.now(UTC)
        await _seed_prev_stat(host_id, 3, db_time_text(read - timedelta(seconds=60)), 3_000_000, 3_000_000)
        rates = await compute_interface_rates(host_id, [_iface(3, 1_000, 1_000)], errors=False, read_at=read)
        assert rates.rates[3]["if_in_rate_bps"] is None
        assert rates.rates[3]["if_out_rate_bps"] is None

    asyncio.run(_go())


def test_a_cato_socket_counter_reset_records_no_spike(rate_db):
    """A Socket's counters restart from zero after a reboot, upgrade or HA
    failover: the interval is skipped (no rate), and the next one is rated
    from the new baseline."""

    async def _go():
        host_id = await _add_host("socket-a.example.com")
        read = datetime.now(UTC)
        await _seed_prev_stat(
            host_id, 4, db_time_text(read - timedelta(seconds=120)), 9_000_000_000_000, 8_000_000_000_000
        )
        reset_row = [_iface(4, 5_000, 6_000)]
        reset = await compute_interface_rates(host_id, reset_row, errors=False, read_at=read - timedelta(seconds=60))
        assert reset.rates[4]["if_in_rate_bps"] is None
        assert reset.rates[4]["if_out_rate_bps"] is None
        assert reset.rates[4]["if_utilization_pct"] is None
        # Store the reset poll: its counters become the new baseline.
        await store_interface_ts_from_poll(host_id, reset_row, reset)
        nxt = await compute_interface_rates(host_id, [_iface(4, 65_000, 126_000)], errors=False, read_at=read)
        # 60_000 octets in 60 s = 8000 bit/s in; 120_000 octets = 16000 bit/s out.
        assert nxt.rates[4]["if_in_rate_bps"] == pytest.approx(8_000)
        assert nxt.rates[4]["if_out_rate_bps"] == pytest.approx(16_000)

    asyncio.run(_go())


def test_an_unread_counter_gives_no_rate_and_keeps_the_stored_counter(rate_db):
    """A column the walk did not return (None) is not a 0: no rate this
    poll, the stored counter and its time stay, and the next read is
    measured against them."""

    async def _go():
        host_id = await _add_host("unread-host")
        t0 = datetime.now(UTC) - timedelta(seconds=120)
        await _seed_prev_stat(host_id, 4, db_time_text(t0), 10_000, 20_000)
        t1 = t0 + timedelta(seconds=60)
        rates = await compute_interface_rates(host_id, [_iface(4, None, 25_000)], errors=False, read_at=t1)
        assert rates.rates[4]["if_in_rate_bps"] is None
        await store_interface_ts_from_poll(host_id, [_iface(4, None, 25_000)], rates)
        stat = await _stat(host_id, 4)
        assert stat["in_octets"] == 10_000
        assert stat["out_octets"] == 20_000
        assert _parse_db_time(stat["polled_at"]) == t0
        ts = await db_module.query_interface_ts(host_id, if_index=4)
        assert ts[0]["in_octets"] is None and ts[0]["in_rate_bps"] is None

        # The next poll reads both: the rate spans the whole 120 s.
        t2 = t0 + timedelta(seconds=120)
        rates = await compute_interface_rates(host_id, [_iface(4, 130_000, 20_000)], errors=False, read_at=t2)
        assert rates.rates[4]["if_in_rate_bps"] == pytest.approx(120_000 * 8 / 120)

    asyncio.run(_go())


def test_an_unread_error_counter_gives_no_rate_and_keeps_the_stored_counters(rate_db):
    async def _go():
        host_id = await _add_host("unread-errors")
        t0 = datetime.now(UTC) - timedelta(seconds=180)
        await db_module.upsert_interface_error_stats_batch(
            host_id, [(5, "Gi0/5", 1, 1, 1, 1)], polled_at=db_time_text(t0)
        )
        await db_module.upsert_interface_error_stats_batch(
            host_id, [(5, "Gi0/5", 2, 2, 2, 2)], polled_at=db_time_text(t0 + timedelta(seconds=60))
        )
        iface = _iface(5, 0, 0, in_errors=None, out_errors=8, in_discards=2, out_discards=2)
        rates = await compute_interface_rates(host_id, [iface], traffic=False, read_at=t0 + timedelta(seconds=120))
        assert rates.rates[5]["if_in_errors_rate"] is None
        assert rates.rates[5]["if_out_errors_rate"] == pytest.approx(6 / 60)
        await store_interface_error_metrics_from_poll(host_id, [iface], rates)
        stored = (await db_module.get_interface_error_stats_for_host(host_id))[0]
        assert (stored["in_errors"], stored["out_errors"]) == (2, 2)
        assert _parse_db_time(stored["polled_at"]) == t0 + timedelta(seconds=60)

    asyncio.run(_go())


def test_the_rate_uses_the_read_time_and_stores_it(rate_db):
    """A result processed late still measures read to read; the stored
    counters carry the read time, not the processing time."""

    async def _go():
        host_id = await _add_host("read-time")
        t0 = datetime.now(UTC) - timedelta(minutes=10)
        await _seed_prev_stat(host_id, 6, db_time_text(t0), 0, 0)
        read = t0 + timedelta(seconds=100)
        res = {"read_at": read.isoformat()}
        assert poll_read_time(res) == read
        iface = _iface(6, 1_000_000, 500_000)
        rates = await compute_interface_rates(host_id, [iface], errors=False, read_at=poll_read_time(res))
        assert rates.rates[6]["if_in_rate_bps"] == pytest.approx(1_000_000 * 8 / 100)
        assert rates.rates[6]["if_out_rate_bps"] == pytest.approx(500_000 * 8 / 100)
        await store_interface_ts_from_poll(host_id, [iface], rates)
        stat = await _stat(host_id, 6)
        assert _parse_db_time(stat["polled_at"]) == read
        assert _parse_db_time(stat["prev_polled_at"]) == t0
        assert stat["counter_source"] == POLL_COUNTER_SOURCE

    asyncio.run(_go())


def test_a_result_without_a_read_time_is_read_now():
    before = datetime.now(UTC)
    assert poll_read_time({}) >= before
    assert poll_read_time({"read_at": "not-a-time"}) >= before


def test_the_poll_does_not_rate_against_topology_counters(rate_db):
    """Topology discovery's counters (32-bit here) are not the poll's
    baseline: no rate, and the poll's write starts its own."""

    async def _go():
        host_id = await _add_host("two-writers")
        t0 = datetime.now(UTC) - timedelta(seconds=120)
        await _seed_prev_stat(host_id, 7, db_time_text(t0), 4_000_000_000, 4_000_000_000, TOPOLOGY_32_COUNTER_SOURCE)
        iface = _iface(7, 9_000_000_000, 9_000_000_000)
        rates = await compute_interface_rates(host_id, [iface], errors=False, read_at=t0 + timedelta(seconds=60))
        assert rates.rates[7]["if_in_rate_bps"] is None
        await store_interface_ts_from_poll(host_id, [iface], rates)
        stat = await _stat(host_id, 7)
        assert stat["counter_source"] == POLL_COUNTER_SOURCE
        assert stat["prev_in_octets"] is None and stat["prev_polled_at"] is None

    asyncio.run(_go())


def test_a_writer_change_starts_a_new_baseline(rate_db):
    """Each upsert from another source than the stored one clears prev_*;
    the same source shifts the counters as before."""

    async def _go():
        host_id = await _add_host("baseline")
        t0 = datetime.now(UTC) - timedelta(minutes=5)
        row = (host_id, 8, "Gi0/8", 1000)
        await db_module.upsert_interface_stats_batch([(*row, 100, 100, db_time_text(t0), POLL_COUNTER_SOURCE)])
        t1 = t0 + timedelta(seconds=60)
        await db_module.upsert_interface_stats_batch([(*row, 200, 200, db_time_text(t1), POLL_COUNTER_SOURCE)])
        stat = await _stat(host_id, 8)
        assert stat["prev_in_octets"] == 100 and _parse_db_time(stat["prev_polled_at"]) == t0
        t2 = t1 + timedelta(seconds=60)
        await db_module.upsert_interface_stats_batch([(*row, 50, 50, db_time_text(t2), TOPOLOGY_HC_COUNTER_SOURCE)])
        stat = await _stat(host_id, 8)
        assert stat["counter_source"] == TOPOLOGY_HC_COUNTER_SOURCE
        assert stat["prev_in_octets"] is None and stat["prev_polled_at"] is None

    asyncio.run(_go())


def test_topology_discovery_leaves_a_recent_poll_row_and_takes_over_a_stale_one(rate_db):
    from netcontrol.routes.topology import _calc_interface_utilization, _write_links_and_stats

    async def _go():
        host_id = await _add_host("topology-writer")
        now = datetime.now(UTC)
        await _seed_prev_stat(host_id, 9, db_time_text(now - timedelta(minutes=2)), 5_000, 5_000)
        await _seed_prev_stat(host_id, 10, db_time_text(now - timedelta(days=2)), 5_000, 5_000)
        read = now.isoformat()
        stats = [
            {
                "host_id": host_id,
                "if_index": i,
                "if_name": f"Gi0/{i}",
                "if_speed_mbps": 1000,
                "in_octets": 7_000,
                "out_octets": 7_000,
                "counter_bits": 32,
                "read_at": read,
            }
            for i in (9, 10, 11)
        ]
        # 11: the walk returned no out counter: nothing stored.
        stats[2]["out_octets"] = None
        await _write_links_and_stats(host_id, [], stats)
        rows = {r["if_index"]: r for r in await db_module.get_interface_stats_for_host(host_id)}
        assert rows[9]["counter_source"] == POLL_COUNTER_SOURCE and rows[9]["in_octets"] == 5_000
        assert rows[10]["counter_source"] == TOPOLOGY_32_COUNTER_SOURCE and rows[10]["in_octets"] == 7_000
        assert rows[10]["prev_in_octets"] is None
        assert 11 not in rows

        # Two 32-bit topology reads: a drop wraps (the 32-bit counter), and
        # the utilization uses both reads' times.
        later = now + timedelta(seconds=100)
        stats = [{**stats[1], "in_octets": 1_000, "out_octets": 1_000, "read_at": later.isoformat()}]
        await _write_links_and_stats(host_id, [], stats)
        stat = await _stat(host_id, 10)
        util = _calc_interface_utilization(stat)
        assert util is not None
        assert util["in_bps"] == round((2**32 - 6_000) * 8 / 100)

    asyncio.run(_go())


def test_the_monitoring_poll_leaves_an_unread_column_unread(monkeypatch, rate_db):
    """A walk that did not return ifHCInOctets for an interface gives None,
    not 0, and the result carries when the counters were read."""
    from snmp_health_fakes import Agent, poll

    rows = {
        "1.3.6.1.2.1.2.2.1.8.1": 1,
        "1.3.6.1.2.1.2.2.1.7.1": 1,
        "1.3.6.1.2.1.31.1.1.1.1.1": "Gi0/1",
        "1.3.6.1.2.1.31.1.1.1.10.1": 4_000,
        "1.3.6.1.2.1.2.2.1.14.1": 3,
    }
    host = {"id": 1, "hostname": "sw-a", "ip_address": "192.0.2.84", "device_type": "cisco_xe"}
    before = datetime.now(UTC)
    result = asyncio.run(poll(monkeypatch, host, Agent(rows)))
    (iface,) = result["if_details"]
    assert iface["in_octets"] is None
    assert iface["out_octets"] == 4_000
    assert iface["in_errors"] == 3
    assert iface["out_errors"] is None
    assert poll_read_time(result) >= before


def test_a_remote_result_keeps_unread_counters_and_its_read_time():
    now = datetime.now(UTC)
    raw = {
        "if_details": [{"if_index": 1, "name": "Gi0/1", "status": "up", "in_octets": None, "out_octets": 7}],
        "read_at": now.isoformat(),
    }
    result, _dropped = remote_poller_protocol.clean_result(1, raw, frozenset())
    assert result["if_details"][0]["in_octets"] is None
    assert result["if_details"][0]["out_octets"] == 7
    assert result["if_details"][0]["in_errors"] is None
    assert result["read_at"] == now.isoformat()
    ahead = {**raw, "read_at": (now + timedelta(hours=1)).isoformat()}
    assert "read_at" not in remote_poller_protocol.clean_result(1, ahead, frozenset())[0]
    from_epoch = _parse_db_time(remote_poller_protocol.read_time(now.timestamp()))
    assert from_epoch is not None and abs((from_epoch - now).total_seconds()) < 0.001


async def _add_socket(hostname: str) -> dict:
    group_id = await db_module.create_group(f"{hostname}-group")
    host_id = await db_module.add_host(group_id, hostname, "192.0.2.10", "cato_socket")
    return await db_module.get_host(host_id)


async def _poll_socket(host: dict, uptime: int, read_at: datetime, details: list[dict]) -> dict:
    res = monitoring._blank_poll_result(host["id"])
    res.update(uptime_seconds=uptime, read_at=db_time_text(read_at), if_details=details)
    await monitoring._process_poll_result(host, res, [], evaluate=False)
    return res["if_rates"]


def _socket_iface(if_index: int, octets: int, in_count: int, out_count: int) -> dict:
    """A Socket interface with 32-bit octet, error and discard counters."""
    row = _iface(if_index, octets, octets, in_errors=in_count, out_errors=out_count)
    row.update(in_discards=in_count, out_discards=out_count, counter_bits=32)
    return row


_ERROR_RATE_KEYS = ("if_in_errors_rate", "if_out_errors_rate", "if_in_discards_rate", "if_out_discards_rate")


def test_a_cato_socket_restart_records_no_error_or_discard_spike(rate_db):
    """After a restart (sysUpTime went back) the interval is skipped for
    every 32-bit counter, those that dropped and those that rose, and the
    next one is rated from the new readings with no earlier rate to compare."""

    async def _go():
        host = await _add_socket("socket-b.example.com")
        t0 = datetime.now(UTC) - timedelta(seconds=180)
        step = timedelta(seconds=60)
        await _poll_socket(host, 864_000, t0, [_socket_iface(1, 50_000, 1_000, 3)])
        await _poll_socket(host, 864_060, t0 + step, [_socket_iface(1, 60_000, 1_000, 3)])

        # In counters dropped (1000 to 5), out counters rose (3 to 9).
        rates = await _poll_socket(host, 30, t0 + 2 * step, [_socket_iface(1, 500, 5, 9)])
        assert [rates[1][key] for key in _ERROR_RATE_KEYS] == [None] * 4
        assert rates[1]["if_in_rate_bps"] is None

        following = [_socket_iface(1, 6_500, 65, 69)]
        computed = await compute_interface_rates(host["id"], following, read_at=t0 + 3 * step)
        assert computed.error_baselines == {}
        rates = await _poll_socket(host, 90, t0 + 3 * step, following)
        assert [rates[1][key] for key in _ERROR_RATE_KEYS] == [pytest.approx(1.0)] * 4
        assert rates[1]["if_in_rate_bps"] == pytest.approx(800)

    asyncio.run(_go())


def test_a_second_cato_socket_restart_soon_after_the_first_records_no_error_or_discard_spike(rate_db):
    """A Socket up 100 s that restarts again reads 50 s: a drop inside the
    decrease slack, still a restart and not a 32-bit wrap."""

    async def _go():
        host = await _add_socket("socket-d.example.com")
        t0 = datetime.now(UTC) - timedelta(seconds=180)
        step = timedelta(seconds=60)
        # An earlier read, so the next ones have an interval to rate.
        await _poll_socket(host, 40, t0, [_socket_iface(1, 50_000, 1_000, 1_000)])
        await _poll_socket(host, 100, t0 + step, [_socket_iface(1, 60_000, 1_000, 1_000)])

        rates = await _poll_socket(host, 50, t0 + 2 * step, [_socket_iface(1, 500, 5, 5)])
        assert [rates[1][key] for key in _ERROR_RATE_KEYS] == [None] * 4

    asyncio.run(_go())


def test_an_interface_not_read_at_the_restart_poll_loses_its_old_counters(rate_db):
    """A restart poll without the interface table still ends the old
    readings: the next poll's drop is not taken for a 32-bit wrap."""

    async def _go():
        host = await _add_socket("socket-c.example.com")
        t0 = datetime.now(UTC) - timedelta(seconds=240)
        step = timedelta(seconds=60)
        await _poll_socket(host, 864_000, t0, [_socket_iface(1, 50_000, 1_000, 1_000)])
        await _poll_socket(host, 864_060, t0 + step, [_socket_iface(1, 60_000, 1_000, 1_000)])
        await _poll_socket(host, 30, t0 + 2 * step, [])

        rates = await _poll_socket(host, 90, t0 + 3 * step, [_socket_iface(1, 500, 5, 5)])
        assert [rates[1][key] for key in _ERROR_RATE_KEYS] == [None] * 4
        assert rates[1]["if_in_rate_bps"] is None

        rates = await _poll_socket(host, 150, t0 + 4 * step, [_socket_iface(1, 6_500, 65, 65)])
        assert [rates[1][key] for key in _ERROR_RATE_KEYS] == [pytest.approx(1.0)] * 4
        assert rates[1]["if_in_rate_bps"] == pytest.approx(800)

    asyncio.run(_go())
