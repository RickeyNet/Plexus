"""The Top lists page's devices by packet loss and by response time
(``GET /api/dashboard/top-device-loss`` and ``top-device-response-time``,
``routes.db.monitoring.get_top_hosts_by_poll_metric``): ranked by the average
of the window, a poll that did not measure the value skipped, cut to the chosen
count and limited to the caller's inventory groups."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db

from mcp_helpers import CsrfClient, admin_client, user_client


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _stamp(minutes: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


async def _polls(rows: list[tuple]) -> None:
    """``rows``: (host_id, response_time_ms or None, packet_loss_pct or None, minutes ago)."""
    for host_id, rt, loss, minutes in rows:
        await db.create_monitoring_poll(host_id, response_time_ms=rt, packet_loss_pct=loss, polled_at=_stamp(minutes))


async def _hosts() -> tuple[int, int, int, int, int]:
    group_a = await db.create_group("rank-site-a")
    group_b = await db.create_group("rank-site-b")
    a = await db.add_host(group_a, "rank-a.example.com", "192.0.2.51")
    b = await db.add_host(group_b, "rank-b.example.com", "198.51.100.52")
    c = await db.add_host(group_a, "rank-c.example.com", "203.0.113.53")
    return group_a, group_b, a, b, c


def _start(hours: int) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


def _samples(a: int, b: int, c: int) -> list[tuple]:
    return [
        # a: loss 10 and 20 (average 15), response 100 and 300 (average 200).
        (a, 100.0, 10.0, 10),
        (a, 300.0, 20.0, 20),
        # a poll that measured nothing is skipped, not read as 0.
        (a, None, None, 15),
        # b: loss 0 in the last hour and 100 three hours ago: average 0 in 1h, 50 in 6h; response 50 and 650.
        (b, 50.0, 0.0, 5),
        (b, 650.0, 100.0, 180),
        # c: never measured anything, and never lost a packet.
        (c, None, None, 5),
    ]


async def test_loss_ranks_by_average_skips_unmeasured_and_zero() -> None:
    _ga, _gb, a, b, c = await _hosts()
    await _polls(_samples(a, b, c))

    hour = await db.get_top_hosts_by_poll_metric("loss", start=_start(1))
    # b averages 0 over the hour and c has no value: neither is listed.
    assert [r["host_id"] for r in hour] == [a]
    assert hour[0]["value"] == pytest.approx(15.0)
    assert hour[0]["peak_value"] == pytest.approx(20.0)
    assert hour[0]["sample_count"] == 2  # the empty poll is not counted
    assert hour[0]["hostname"] == "rank-a.example.com"
    assert hour[0]["ip_address"] == "192.0.2.51"

    six = await db.get_top_hosts_by_poll_metric("loss", start=_start(6))
    assert [(r["host_id"], round(r["value"], 1)) for r in six] == [(b, 50.0), (a, 15.0)]
    assert [r["host_id"] for r in await db.get_top_hosts_by_poll_metric("loss", start=_start(6), limit=1)] == [b]


async def test_response_time_ranks_by_average_in_milliseconds() -> None:
    group_a, _gb, a, b, c = await _hosts()
    await _polls(_samples(a, b, c))

    hour = await db.get_top_hosts_by_poll_metric("response_time", start=_start(1))
    assert [(r["host_id"], r["value"]) for r in hour] == [(a, pytest.approx(200.0)), (b, pytest.approx(50.0))]
    assert hour[0]["peak_value"] == pytest.approx(300.0)
    six = await db.get_top_hosts_by_poll_metric("response_time", start=_start(6))
    assert [r["host_id"] for r in six] == [b, a]  # the 650 ms poll lifts b to an average of 350
    assert six[0]["value"] == pytest.approx(350.0)
    assert [
        r["host_id"]
        for r in await db.get_top_hosts_by_poll_metric("response_time", start=_start(6), group_ids=[group_a])
    ] == [a]
    assert await db.get_top_hosts_by_poll_metric("response_time", start=_start(6), group_ids=[]) == []


async def test_no_polls_gives_an_empty_list() -> None:
    await _hosts()
    assert await db.get_top_hosts_by_poll_metric("loss", start=_start(24)) == []
    assert await db.get_top_hosts_by_poll_metric("response_time", start=_start(24)) == []


async def test_equal_averages_order_by_host() -> None:
    _ga, _gb, a, b, _c = await _hosts()
    await _polls([(b, 10.0, 5.0, 5), (a, 10.0, 5.0, 5)])
    assert [r["host_id"] for r in await db.get_top_hosts_by_poll_metric("response_time", start=_start(1))] == [a, b]
    assert [r["host_id"] for r in await db.get_top_hosts_by_poll_metric("loss", start=_start(1))] == [a, b]


def test_the_api_lists_only_the_devices_of_the_callers_groups(admin) -> None:
    group_a, _group_b, a, b, c = admin.raw.portal.call(_hosts)
    admin.raw.portal.call(_polls, _samples(a, b, c))

    loss = admin.get("/api/dashboard/top-device-loss?range=6h&limit=5")
    assert loss.status_code == 200, loss.text
    assert loss.json()["range"] == "6h"
    assert [d["host_id"] for d in loss.json()["devices"]] == [b, a]
    rt = admin.get("/api/dashboard/top-device-response-time?range=1h&limit=1").json()
    assert rt["range"] == "1h"
    assert [d["host_id"] for d in rt["devices"]] == [a]
    for path in ("top-device-loss", "top-device-response-time"):
        assert admin.get(f"/api/dashboard/{path}?range=7d").json()["range"] == "6h"
        assert admin.get(f"/api/dashboard/{path}?limit=101").status_code == 422
        assert admin.get(f"/api/dashboard/{path}?limit=0").status_code == 422

    scoped = user_client(admin, "rank-reader", features=["dashboard"], read_groups=[group_a])
    for path in ("top-device-loss", "top-device-response-time"):
        mine = scoped.get(f"/api/dashboard/{path}?range=24h").json()["devices"]
        assert {d["host_id"] for d in mine} == {a}
    outsider = user_client(admin, "rank-outsider", features=["inventory"])
    assert outsider.get("/api/dashboard/top-device-loss").status_code == 403
    assert outsider.get("/api/dashboard/top-device-response-time").status_code == 403
