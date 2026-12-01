"""The dashboard's interfaces with the most errors
(``GET /api/dashboard/top-interface-errors``,
``routes.db.metrics.get_top_interfaces_by_errors``): ranked by the average
in plus out error rate of the window, only interfaces with an error,
discards left out, and limited to the caller's inventory groups."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db

from mcp_helpers import CsrfClient, admin_client, user_client

IN_RATE, OUT_RATE = "if_in_errors_rate", "if_out_errors_rate"


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _labels(if_index: int, if_name: str) -> str:
    # The labels the poll writes (metrics_engine.store_interface_error_metrics_from_poll).
    return json.dumps({"if_index": if_index, "if_name": if_name})


async def _insert(rows: list[tuple]) -> None:
    """``rows``: (host_id, metric, labels_json, value, minutes ago)."""
    now = datetime.now(UTC).replace(microsecond=0)
    conn = await db.get_db()
    try:
        for host_id, metric, labels, value, minutes in rows:
            await conn.execute(
                "INSERT INTO metric_samples (host_id, metric_name, labels_json, value, sampled_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (host_id, metric, labels, value, now - timedelta(minutes=minutes)),
            )
        await conn.commit()
    finally:
        await conn.close()


def _samples(a: int, b: int) -> list[tuple]:
    return [
        # a Gi0/1: 2 + 1 errors/s on average.
        (a, IN_RATE, _labels(1, "Gi0/1"), 3.0, 10),
        (a, IN_RATE, _labels(1, "Gi0/1"), 1.0, 20),
        (a, OUT_RATE, _labels(1, "Gi0/1"), 1.0, 10),
        # a Gi0/2: no error at all, not listed.
        (a, IN_RATE, _labels(2, "Gi0/2"), 0.0, 10),
        (a, OUT_RATE, _labels(2, "Gi0/2"), 0.0, 10),
        # a Gi0/3: discards only, not listed.
        (a, "if_in_discards_rate", _labels(3, "Gi0/3"), 50.0, 10),
        # b eth0: 0.5 errors/s now, a burst 3 hours ago.
        (b, OUT_RATE, _labels(7, "eth0"), 0.5, 5),
        (b, OUT_RATE, _labels(7, "eth0"), 100.0, 180),
    ]


async def _two_hosts() -> tuple[int, int, int, int]:
    group_a = await db.create_group("errors-site-a")
    group_b = await db.create_group("errors-site-b")
    host_a = await db.add_host(group_a, "edge-a.example.com", "192.0.2.31")
    host_b = await db.add_host(group_b, "edge-b.example.com", "198.51.100.32")
    return group_a, group_b, host_a, host_b


async def test_interfaces_rank_by_average_error_rate_in_the_window() -> None:
    group_a, _group_b, host_a, host_b = await _two_hosts()
    await _insert(_samples(host_a, host_b))

    hour = await db.get_top_interfaces_by_errors(hours=1)
    assert [(r["host_id"], r["if_index"], r["if_name"]) for r in hour] == [
        (host_a, 1, "Gi0/1"),
        (host_b, 7, "eth0"),
    ]
    first = hour[0]
    assert first["hostname"] == "edge-a.example.com"
    assert first["in_errors_per_sec"] == pytest.approx(2.0)
    assert first["out_errors_per_sec"] == pytest.approx(1.0)
    assert first["errors_per_sec"] == pytest.approx(3.0)
    assert first["peak_errors_per_sec"] == pytest.approx(3.0)
    assert hour[1]["in_errors_per_sec"] == 0

    # Over 6 hours the burst puts eth0 first.
    six = await db.get_top_interfaces_by_errors(hours=6)
    assert [(r["host_id"], r["errors_per_sec"]) for r in six] == [
        (host_b, pytest.approx(50.25)),
        (host_a, pytest.approx(3.0)),
    ]
    assert [r["host_id"] for r in await db.get_top_interfaces_by_errors(hours=6, limit=1)] == [host_b]
    assert [r["host_id"] for r in await db.get_top_interfaces_by_errors(hours=6, group_ids=[group_a])] == [host_a]
    assert await db.get_top_interfaces_by_errors(hours=6, group_ids=[]) == []


def test_the_api_lists_only_the_interfaces_of_the_callers_groups(admin) -> None:
    group_a, _group_b, host_a, host_b = admin.raw.portal.call(_two_hosts)
    admin.raw.portal.call(_insert, _samples(host_a, host_b))

    reply = admin.get("/api/dashboard/top-interface-errors?range=1h&limit=5")
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["range"] == "1h"
    assert [(i["host_id"], i["if_name"]) for i in body["interfaces"]] == [(host_a, "Gi0/1"), (host_b, "eth0")]
    # An unknown range is the default 6 hours.
    assert admin.get("/api/dashboard/top-interface-errors?range=7d").json()["range"] == "6h"
    assert admin.get("/api/dashboard/top-interface-errors?limit=21").status_code == 422

    scoped = user_client(admin, "errors-reader", features=["dashboard"], read_groups=[group_a])
    mine = scoped.get("/api/dashboard/top-interface-errors?range=24h").json()["interfaces"]
    assert [i["host_id"] for i in mine] == [host_a]

    no_feature = user_client(admin, "errors-outsider", features=["inventory"])
    assert no_feature.get("/api/dashboard/top-interface-errors").status_code == 403
