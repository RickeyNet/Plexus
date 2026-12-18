"""The capacity report lists each interface's daily utilization line and when it
reaches a threshold, from known history, for hosts the caller may read.

Every name and address below is invented test data.
"""

from __future__ import annotations

import asyncio

from mcp_helpers import admin_client
from test_interface_history_tiers import _daily_utilization
from test_object_changes import _scoped_client


def _host(admin, gid, name, ip):
    return int(
        admin.post(
            f"/api/inventory/{gid}/hosts",
            json={"hostname": name, "ip_address": ip, "device_type": "cisco_ios"},
        ).json()["id"]
    )


def _seed(admin):
    gid = int(admin.post("/api/inventory", json={"name": "Lab"}).json()["id"])
    h1 = _host(admin, gid, "cap-sw1", "192.0.2.61")
    h2 = _host(admin, gid, "cap-sw2", "192.0.2.62")

    async def seed():
        await _daily_utilization(h1, 1, [50.0 + d for d in range(10)])  # 59% yesterday, +1 a day
        await _daily_utilization(h1, 2, [30.0 - d for d in range(10)], name="Gi0/2")  # falling
        await _daily_utilization(h1, 3, [50.0], name="Gi0/3")  # one day: no line
        await _daily_utilization(h2, 1, [90.0] * 5 + [91.0] * 5, name="Gi0/1")  # over already

    asyncio.run(seed())
    return gid, h1, h2


def _generate(client, params):
    return client.post("/api/reports/generate", json={"report_type": "capacity", "parameters": params})


def test_capacity_report_lists_known_trends_soonest_first_and_skips_missing_data(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    _gid, h1, h2 = _seed(admin)
    resp = _generate(admin, {"days": 30})
    assert resp.status_code == 200, resp.text
    rows = resp.json()["rows"]
    assert [(r["host_id"], r["if_name"], r["status"]) for r in rows] == [
        (h2, "Gi0/1", "at threshold"),
        (h1, "Gi0/1", "heading for threshold"),
        (h1, "Gi0/2", "not heading for threshold"),
    ]  # Gi0/3 has one day of history: not listed
    over, rising, falling = rows
    assert (over["days_until_threshold"], over["latest_utilization_pct"], over["threshold_pct"]) == (0, 91.0, 80.0)
    assert (rising["days_of_history"], rising["latest_utilization_pct"], rising["peak_utilization_pct"]) == (
        10,
        59.0,
        59.0,
    )
    assert rising["slope_pct_per_day"] == 1.0
    # 59% a day and a bit ago, +1 a day: 20 days to 80%, less the part of today gone (19 after noon UTC).
    assert 19 <= rising["days_until_threshold"] <= 21 and rising["threshold_date"]
    assert falling["days_until_threshold"] == "" and falling["threshold_date"] == ""
    tight = _generate(admin, {"days": 30, "threshold_pct": 60}).json()["rows"]
    assert next(r for r in tight if r["host_id"] == h1 and r["if_name"] == "Gi0/1")["days_until_threshold"] <= 2


def test_capacity_report_with_no_history_is_empty_and_bad_input_is_refused(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    gid, h1, _h2 = _seed(admin)
    assert _generate(admin, {"days": 1}).json()["rows"] == []
    empty = int(admin.post("/api/inventory", json={"name": "Empty"}).json()["id"])
    assert _generate(admin, {"group_id": empty, "days": 30}).json()["rows"] == []
    only = _generate(admin, {"group_id": gid, "host_id": h1, "days": 30}).json()["rows"]
    assert {r["host_id"] for r in only} == {h1}
    assert _generate(admin, {"days": 0}).status_code == 422
    assert _generate(admin, {"threshold_pct": 0}).status_code == 422
    assert _generate(admin, {"threshold_pct": "high"}).status_code == 422


def test_capacity_report_for_a_scoped_user_holds_only_readable_hosts(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    gid, h1, h2 = _seed(admin)
    edge = int(admin.post("/api/inventory", json={"name": "Edge"}).json()["id"])
    edge_host = _host(admin, edge, "cap-edge1", "198.51.100.61")
    asyncio.run(_daily_utilization(edge_host, 1, [70.0 + d for d in range(10)]))
    scoped = _scoped_client(admin, "capacity-reader", gid, ["reports"])
    ok = _generate(scoped, {"group_id": gid, "days": 30})
    assert ok.status_code == 200, ok.text
    assert {r["host_id"] for r in ok.json()["rows"]} == {h1, h2}
    assert _generate(scoped, {"group_id": edge, "days": 30}).status_code == 404
    assert _generate(scoped, {"days": 30}).status_code == 403
