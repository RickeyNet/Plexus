"""Custom ``start``/``end`` windows of the chart endpoints: metric series,
interface series and QoS class history."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db_module
from fastapi import HTTPException
from netcontrol import qos_health
from netcontrol.routes import metrics_engine
from netcontrol.routes.shared import custom_window

import pg_raw
from mcp_helpers import admin_client

_SAMPLE = (
    "INSERT INTO metric_samples (host_id, metric_name, labels_json, value, sampled_at) VALUES ($1, $2, $3, $4, $5)"
)
_IF_SAMPLE = (
    "INSERT INTO interface_ts (host_id, if_index, if_name, if_speed_mbps, in_octets, out_octets,"
    " in_rate_bps, sampled_at) VALUES ($1, 1, 'Gi0/1', 1000, 0, 0, $2, $3)"
)


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


async def _host() -> int:
    gid = await db_module.create_group("window-group")
    return await db_module.add_host(gid, "window-sw.example.com", "192.0.2.41")


def _iso(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_time_window_needs_both_ends_in_order():
    assert custom_window(None, None) is None
    past = datetime.now(UTC) - timedelta(days=2)
    since, until = custom_window(_iso(past), "2999-01-01T00:00:00Z")
    assert until <= datetime.now(UTC) and since < until
    for start, end in (
        (_iso(past), None),
        (None, _iso(past)),
        ("yesterday", _iso(past)),
        (_iso(past), _iso(past)),
        ("2999-01-01T00:00:00Z", "2999-01-02T00:00:00Z"),
    ):
        with pytest.raises(HTTPException) as err:
            custom_window(start, end)
        assert err.value.status_code == 400


def test_resolution_follows_how_old_the_window_is():
    auto = metrics_engine._auto_resolution
    day = timedelta(days=1)
    assert auto(day, 1, age=day)[0] == "raw"
    # The period before a 24 h range, asked for a moment ago.
    assert auto(day, 1, age=timedelta(hours=48, seconds=2))[0] == "raw"
    assert auto(day, 1, age=timedelta(hours=49)) == ("hourly", 0)
    assert auto(day, 1, age=timedelta(days=10)) == ("hourly", 0)
    assert auto(day, 1, age=timedelta(days=100)) == ("daily", 0)
    source = metrics_engine._interface_window_source
    assert source(day, timedelta(days=10)) == (None, 300)
    assert source(timedelta(minutes=5), day) == (None, 60)
    assert source(day, timedelta(days=60)) == ("hourly", 3600)
    assert source(day, timedelta(days=200)) == ("daily", 86400)


def test_chart_endpoints_keep_to_the_window(admin):
    host = asyncio.run(_host())
    now = datetime.now(UTC).replace(microsecond=0)
    old, inside, after = (now - timedelta(hours=h) for h in (30, 20, 5))

    labels = qos_health.series_labels("Gi0/1", "output", "", "voice", "")

    async def seed():
        for at, value in ((old, 10.0), (inside, 20.0), (after, 90.0)):
            await pg_raw.execute(_SAMPLE, host, "cpu_percent", "{}", value, at)
            await pg_raw.execute(_SAMPLE, host, qos_health.CLASS_METRICS[0], labels, value, at)
            await pg_raw.execute(_IF_SAMPLE, host, value, at)

    asyncio.run(seed())
    window = f"start={_iso(now - timedelta(hours=24))}&end={_iso(now - timedelta(hours=10))}"

    got = admin.get(f"/api/metrics/query?metric=cpu_percent&host={host}&{window}")
    assert got.status_code == 200, got.text
    assert got.json()["range"] == "custom"
    assert [row["value"] for row in got.json()["data"]] == [20.0]

    got = admin.get(f"/api/metrics/interfaces/{host}?{window}")
    assert got.status_code == 200, got.text
    body = got.json()
    assert (body["range"], body["latest"]) == ("custom", [])
    assert [row["in_rate_bps"] for row in body["data"]] == [20.0]
    assert body["p95"][0]["in_rate_bps"] == pytest.approx(20.0)

    qos = f"/api/monitoring/hosts/{host}/qos/history?if_name=Gi0/1&direction=output&class=voice&{window}"
    got = admin.get(qos)
    assert got.status_code == 200, got.text
    body = got.json()
    assert (body["range"], body["source"]) == ("custom", "raw")
    assert [value for _, value in body["series"][qos_health.CLASS_METRICS[0]]] == [20.0]

    for url in (
        f"/api/metrics/query?metric=cpu_percent&start={_iso(now)}",
        f"/api/metrics/interfaces/{host}?start=junk&end={_iso(now)}",
    ):
        assert admin.get(url).status_code == 400
