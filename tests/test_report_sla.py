"""The SLA report lists each polled host's SLA figures over a known window,
only for hosts the caller may read.

Every name and address below is invented test data.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import routes.database as db

from mcp_helpers import admin_client
from test_object_changes import _scoped_client


def _seed(admin):
    gid = int(admin.post("/api/inventory", json={"name": "Lab"}).json()["id"])
    hid = int(
        admin.post(
            f"/api/inventory/{gid}/hosts",
            json={"hostname": "sla-sw1", "ip_address": "192.0.2.31", "device_type": "cisco_ios"},
        ).json()["id"]
    )
    other = int(
        admin.post(
            f"/api/inventory/{gid}/hosts",
            json={"hostname": "sla-sw2", "ip_address": "192.0.2.32", "device_type": "cisco_ios"},
        ).json()["id"]
    )
    when = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    for host, status in ((hid, "ok"), (hid, "ok"), (hid, "error"), (other, "ok")):
        asyncio.run(db.create_monitoring_poll(host, poll_status=status, response_time_ms=10.0, polled_at=when))
    return gid, hid, other


def test_sla_report_has_known_host_window_and_figures(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    gid, hid, _other = _seed(admin)
    resp = admin.post(
        "/api/reports/generate",
        json={"report_type": "sla", "parameters": {"group_id": gid, "host_id": hid, "days": 7}},
    )
    assert resp.status_code == 200, resp.text
    rows = resp.json()["rows"]
    assert [r["hostname"] for r in rows] == ["sla-sw1"]
    row = rows[0]
    start = datetime.strptime(row["window_start"], "%Y-%m-%d %H:%M:%S")
    end = datetime.strptime(row["window_end"], "%Y-%m-%d %H:%M:%S")
    assert end - start == timedelta(days=7)
    assert row["total_polls"] == 3
    assert row["avg_latency_ms"] == 10.0
    assert row["group_id"] == gid


def test_sla_report_rejects_a_bad_window(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    resp = admin.post("/api/reports/generate", json={"report_type": "sla", "parameters": {"days": 0}})
    assert resp.status_code == 422


def test_sla_report_shows_the_evaluated_target_result(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    gid, hid, other = _seed(admin)
    # Mean latency is 10 ms: a 5 ms target is breached for sla-sw1 only.
    created = admin.post(
        "/api/sla/targets",
        json={
            "name": "Latency target",
            "metric": "latency",
            "target_value": 5,
            "warning_value": 4,
            "window_days": 30,
            "host_id": hid,
        },
    )
    assert created.status_code == 201, created.text
    assert admin.post("/api/sla/evaluate").status_code == 200
    resp = admin.post("/api/reports/generate", json={"report_type": "sla", "parameters": {"group_id": gid, "days": 7}})
    assert resp.status_code == 200, resp.text
    by_name = {r["hostname"]: r for r in resp.json()["rows"]}
    assert by_name["sla-sw1"]["sla_target_status"] == "breach"
    assert by_name["sla-sw2"]["sla_target_status"] == ""


def test_sla_report_for_a_scoped_user_holds_only_readable_hosts(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    gid, _hid, _other = _seed(admin)
    edge = int(admin.post("/api/inventory", json={"name": "Edge"}).json()["id"])
    edge_host = int(
        admin.post(
            f"/api/inventory/{edge}/hosts",
            json={"hostname": "sla-edge1", "ip_address": "198.51.100.31", "device_type": "cisco_ios"},
        ).json()["id"]
    )
    when = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    asyncio.run(db.create_monitoring_poll(edge_host, response_time_ms=20.0, polled_at=when))
    scoped = _scoped_client(admin, "sla-reader", gid, ["reports"])

    def run(params):
        return scoped.post("/api/reports/generate", json={"report_type": "sla", "parameters": params})

    ok = run({"group_id": gid, "days": 7})
    assert ok.status_code == 200, ok.text
    assert {r["hostname"] for r in ok.json()["rows"]} == {"sla-sw1", "sla-sw2"}
    assert run({"group_id": edge, "days": 7}).status_code == 404
    assert run({"host_id": edge_host, "days": 7}).status_code == 404
    assert run({"days": 7}).status_code == 403
