"""The alert report lists each source's alert count, mean time to resolve and
unresolved alerts over a known window, only for hosts the caller may read.

Every name and address below is invented test data.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import routes.database as db

from mcp_helpers import admin_client
from test_object_changes import _scoped_client

_NOW = datetime.now(UTC).replace(microsecond=0)


def _ts(minutes_ago: int | None) -> str | None:
    return None if minutes_ago is None else (_NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")


def _host(admin, gid, name, ip):
    return int(
        admin.post(
            f"/api/inventory/{gid}/hosts",
            json={"hostname": name, "ip_address": ip, "device_type": "cisco_ios"},
        ).json()["id"]
    )


async def _alerts(rows):
    conn = await db.get_db()
    try:
        for i, (host, created, cleared, resolved, acked, auto_clear, subject) in enumerate(rows):
            await conn.execute(
                "INSERT INTO monitoring_alerts (host_id, alert_type, metric, message, dedup_key, created_at,"
                " cleared_at, resolved_at, acknowledged, acknowledged_at, auto_clear, subject_kind, subject_ref,"
                " subject_name) VALUES (?, 'threshold', 'cpu', 'x', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    host,
                    f"rep:{host}:{i}:{created}",
                    _ts(created),
                    _ts(cleared),
                    _ts(resolved),
                    1 if acked is not None else 0,
                    _ts(acked),
                    auto_clear,
                    subject[0],
                    subject[1],
                    subject[2],
                ),
            )
        await conn.commit()
    finally:
        await conn.close()


_NO = ("", "", "")


def _seed(admin):
    gid = int(admin.post("/api/inventory", json={"name": "Lab"}).json()["id"])
    h1 = _host(admin, gid, "alr-sw1", "192.0.2.41")
    h2 = _host(admin, gid, "alr-sw2", "192.0.2.42")
    # host, created, cleared, resolved, acknowledged_at, auto_clear, subject
    asyncio.run(
        _alerts(
            [
                (h1, 100, 60, None, None, 1, _NO),  # cleared after 40
                (h1, 90, None, 70, 70, 1, _NO),  # resolved by an operator after 20
                (h1, 30, None, None, None, 1, _NO),  # still open
                (h1, 20, None, None, 10, 1, _NO),  # held: acknowledged, source has not cleared it
                (h2, 50, 20, None, None, 1, _NO),  # cleared after 30
                (None, 40, None, None, 25, 0, ("probe", "7", "edge probe")),  # closed by the ack after 15
                (h1, 60 * 24 * 40, 60 * 24 * 40 - 5, None, None, 1, _NO),  # 40 days ago: outside 7 days
            ]
        )
    )
    return gid, h1, h2


def _generate(client, params):
    return client.post("/api/reports/generate", json={"report_type": "alert", "parameters": params})


def test_alert_report_counts_lifetimes_and_unresolved_per_source(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    _gid, h1, h2 = _seed(admin)
    resp = _generate(admin, {"days": 7})
    assert resp.status_code == 200, resp.text
    rows = resp.json()["rows"]
    assert [(r["source_type"], r["source_name"]) for r in rows] == [
        ("host", "alr-sw1"),
        ("host", "alr-sw2"),
        ("probe", "edge probe"),
    ]
    one, two, probe = rows
    assert one["host_id"] == h1 and two["host_id"] == h2 and probe["host_id"] is None
    assert (one["alert_count"], one["resolved_count"], one["unresolved_count"]) == (4, 2, 2)
    assert one["avg_mttr_minutes"] == 30.0  # (40 + 20) / 2
    assert one["oldest_unresolved_at"] == _ts(30)
    assert (two["alert_count"], two["unresolved_count"], two["avg_mttr_minutes"]) == (1, 0, 30.0)
    assert two["oldest_unresolved_at"] == ""
    assert (probe["alert_count"], probe["resolved_count"], probe["avg_mttr_minutes"]) == (1, 1, 15.0)
    end = datetime.strptime(one["window_end"], "%Y-%m-%d %H:%M:%S")
    assert end - datetime.strptime(one["window_start"], "%Y-%m-%d %H:%M:%S") == timedelta(days=7)


def test_alert_report_window_and_host_filter(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    gid, h1, _h2 = _seed(admin)
    wide = _generate(admin, {"days": 60}).json()["rows"]
    assert next(r for r in wide if r["host_id"] == h1)["alert_count"] == 5
    only = _generate(admin, {"group_id": gid, "host_id": h1, "days": 7}).json()["rows"]
    assert [r["host_id"] for r in only] == [h1]
    assert _generate(admin, {"days": 0}).status_code == 422


def test_alert_report_for_a_scoped_user_holds_only_readable_hosts(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    gid, h1, h2 = _seed(admin)
    edge = int(admin.post("/api/inventory", json={"name": "Edge"}).json()["id"])
    edge_host = _host(admin, edge, "alr-edge1", "198.51.100.41")
    asyncio.run(_alerts([(edge_host, 10, None, None, None, 1, _NO)]))
    scoped = _scoped_client(admin, "alert-reader", gid, ["reports"])
    ok = _generate(scoped, {"group_id": gid, "days": 7})
    assert ok.status_code == 200, ok.text
    assert {r["host_id"] for r in ok.json()["rows"]} == {h1, h2}  # no edge host, no probe alert
    assert _generate(scoped, {"group_id": edge, "days": 7}).status_code == 404
    assert _generate(scoped, {"days": 7}).status_code == 403
