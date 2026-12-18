"""The Top lists page's interfaces by utilization percent
(``GET /api/dashboard/top-interface-utilization``,
``routes.db.metrics.get_top_interfaces_by_utilization``): ranked by the
average utilization percent of the window, cut to the chosen count, and
limited to the caller's inventory groups."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db

from mcp_helpers import CsrfClient, admin_client, user_client


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


async def _insert(rows: list[tuple]) -> None:
    """``rows``: (host_id, if_index, if_name, utilization_pct or None, minutes ago)."""
    now = datetime.now(UTC).replace(microsecond=0)
    conn = await db.get_db()
    try:
        for host_id, if_index, if_name, util, minutes in rows:
            await conn.execute(
                "INSERT INTO interface_ts (host_id, if_index, if_name, if_speed_mbps, in_octets, out_octets, "
                "utilization_pct, sampled_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (host_id, if_index, if_name, 1000, 0, 0, util, now - timedelta(minutes=minutes)),
            )
        await conn.commit()
    finally:
        await conn.close()


def _samples(a: int, b: int) -> list[tuple]:
    return [
        # a Gi0/1: average 40, peak 60.
        (a, 1, "Gi0/1", 60.0, 10),
        (a, 1, "Gi0/1", 20.0, 20),
        # a Gi0/2: average 30.
        (a, 2, "Gi0/2", 30.0, 10),
        # a Gi0/3: no utilization stored, not listed.
        (a, 3, "Gi0/3", None, 10),
        # b eth0: 50 now, a 100 burst 3 hours ago: average 50 in 1h, 75 in 6h.
        (b, 7, "eth0", 50.0, 5),
        (b, 7, "eth0", 100.0, 180),
    ]


async def _two_hosts() -> tuple[int, int, int, int]:
    group_a = await db.create_group("util-site-a")
    group_b = await db.create_group("util-site-b")
    host_a = await db.add_host(group_a, "util-a.example.com", "192.0.2.41")
    host_b = await db.add_host(group_b, "util-b.example.com", "198.51.100.42")
    return group_a, group_b, host_a, host_b


def _start(hours: int) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


async def test_interfaces_rank_by_average_utilization_in_the_window() -> None:
    group_a, _group_b, host_a, host_b = await _two_hosts()
    await _insert(_samples(host_a, host_b))

    hour = await db.get_top_interfaces_by_utilization(start=_start(1))
    assert [(r["host_id"], r["if_index"]) for r in hour] == [(host_b, 7), (host_a, 1), (host_a, 2)]
    assert [r["utilization_pct"] for r in hour] == [pytest.approx(50.0), pytest.approx(40.0), pytest.approx(30.0)]
    assert hour[1]["peak_utilization_pct"] == pytest.approx(60.0)
    assert hour[1]["sample_count"] == 2
    assert hour[1]["hostname"] == "util-a.example.com"
    assert hour[1]["if_name"] == "Gi0/1"

    # Over 6 hours the burst lifts eth0 to 75.
    six = await db.get_top_interfaces_by_utilization(start=_start(6))
    assert six[0]["utilization_pct"] == pytest.approx(75.0)

    # The count cuts the list after ordering.
    assert [r["if_index"] for r in await db.get_top_interfaces_by_utilization(start=_start(1), limit=2)] == [7, 1]
    assert [r["host_id"] for r in await db.get_top_interfaces_by_utilization(start=_start(1), group_ids=[group_a])] == [
        host_a,
        host_a,
    ]
    assert await db.get_top_interfaces_by_utilization(start=_start(1), group_ids=[]) == []


async def test_equal_utilization_orders_by_host_then_interface() -> None:
    _ga, _gb, host_a, host_b = await _two_hosts()
    await _insert([(host_b, 1, "x", 10.0, 5), (host_a, 9, "y", 10.0, 5), (host_a, 2, "z", 10.0, 5)])
    rows = await db.get_top_interfaces_by_utilization(start=_start(1))
    assert [(r["host_id"], r["if_index"]) for r in rows] == [(host_a, 2), (host_a, 9), (host_b, 1)]


def test_the_api_lists_only_the_interfaces_of_the_callers_groups(admin) -> None:
    group_a, _group_b, host_a, host_b = admin.raw.portal.call(_two_hosts)
    admin.raw.portal.call(_insert, _samples(host_a, host_b))

    reply = admin.get("/api/dashboard/top-interface-utilization?range=1h&limit=2")
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["range"] == "1h"
    assert [(i["host_id"], i["if_index"]) for i in body["interfaces"]] == [(host_b, 7), (host_a, 1)]
    assert admin.get("/api/dashboard/top-interface-utilization?range=7d").json()["range"] == "6h"
    assert admin.get("/api/dashboard/top-interface-utilization?limit=101").status_code == 422
    assert admin.get("/api/dashboard/top-interface-utilization?limit=0").status_code == 422

    scoped = user_client(admin, "util-reader", features=["dashboard"], read_groups=[group_a])
    mine = scoped.get("/api/dashboard/top-interface-utilization?range=24h").json()["interfaces"]
    assert {i["host_id"] for i in mine} == {host_a}

    outsider = user_client(admin, "util-outsider", features=["inventory"])
    assert outsider.get("/api/dashboard/top-interface-utilization").status_code == 403
