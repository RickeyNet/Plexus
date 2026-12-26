"""The latest poll per host and the alert list, searched, paged and counted
in SQL: past the default page of 200 every host can be listed, found and
counted, the object scope narrows the list, the search and the total alike,
and the dashboard's ``device_health`` holds the whole polled fleet. The open
alerts of each rule (Configure > Rules) and the list narrowed to one alert
rule (``rule_id``) are counted in SQL too.

Every name and address here is invented (documentation ranges only)."""

from __future__ import annotations

import asyncio
import csv
import io

import netcontrol.app as app_module
import pytest
import routes.database as db
from netcontrol.routes import state

from mcp_helpers import CsrfClient, admin_client, user_client

HOSTS = 250  # more than the default page of 200


def _address(i: int) -> str:
    return f"192.0.2.{i + 1}" if i < 200 else f"198.51.100.{i - 199}"


async def _sql_many(query: str, rows: list[tuple]) -> None:
    conn = await db.get_db()
    try:
        await conn.executemany(query, rows)
        await conn.commit()
    finally:
        await conn.close()


async def _world() -> dict:
    """Two groups, east (even hosts) and west (odd), ``HOSTS`` polled hosts
    ``dev-000`` .. ``dev-249`` plus one whose name holds LIKE wildcards, one
    host never polled, and per host an open alert (``cpu`` on even hosts,
    ``route_churn`` on odd ones; every tenth is critical) and, on every
    fifth host, an acknowledged one."""
    east = await db.create_group("east")
    west = await db.create_group("west")
    hosts = [((east if i % 2 == 0 else west), f"dev-{i:03d}.example.com", _address(i)) for i in range(HOSTS)]
    hosts.append((east, "lab_a%b.example.com", "203.0.113.5"))
    await _sql_many("INSERT INTO hosts (group_id, hostname, ip_address) VALUES (?, ?, ?)", hosts)
    await db.add_host(east, "unpolled.example.com", "203.0.113.9")
    conn = await db.get_db(read_only=True)
    try:
        cursor = await conn.execute("SELECT id, hostname FROM hosts ORDER BY hostname")
        ids = {r["hostname"]: r["id"] for r in db.rows_to_list(await cursor.fetchall())}
    finally:
        await conn.close()
    polled = [ids[h[1]] for h in hosts]
    await _sql_many(
        "INSERT INTO monitoring_polls (host_id, poll_status, polled_at) VALUES (?, 'ok', datetime('now'))",
        [(hid,) for hid in polled],
    )
    alerts = []
    for i, hid in enumerate(polled[:HOSTS]):
        metric = "cpu" if i % 2 == 0 else "route_churn"
        severity = "critical" if i % 10 == 0 else "warning"
        alerts.append((hid, metric, f"{metric} alert on dev-{i:03d}", severity, 0, f"k{i}"))
        if i % 5 == 0:
            alerts.append((hid, metric, f"old {metric} alert on dev-{i:03d}", "warning", 1, f"old{i}"))
    await _sql_many(
        """INSERT INTO monitoring_alerts (host_id, metric, message, severity, acknowledged, dedup_key)
           VALUES (?, ?, ?, ?, ?, ?)""",
        alerts,
    )
    return {"east": east, "west": west, "ids": ids, "polled": polled}


def _names(rows: list[dict]) -> list[str]:
    return [r["hostname"] for r in rows]


# ── Latest polls ─────────────────────────────────────────────────────────────


async def test_latest_polls_page_search_and_total():
    await _world()
    default = await db.get_latest_monitoring_polls()
    assert len(default) == 200
    everything = await db.get_latest_monitoring_polls(limit=None)
    assert len(everything) == HOSTS + 1  # the unpolled host is not listed
    assert await db.count_latest_monitoring_polls() == HOSTS + 1
    assert _names(everything) == sorted(_names(everything))

    # The last host by name and by address, both past the first page.
    assert _names(await db.get_latest_monitoring_polls(search="DEV-249")) == ["dev-249.example.com"]
    assert _names(await db.get_latest_monitoring_polls(search="198.51.100.50")) == ["dev-249.example.com"]
    assert await db.count_latest_monitoring_polls(search="dev-24") == 10

    # Wildcards in the search are literal characters.
    assert _names(await db.get_latest_monitoring_polls(search="_")) == ["lab_a%b.example.com"]
    assert _names(await db.get_latest_monitoring_polls(search="%")) == ["lab_a%b.example.com"]
    assert await db.count_latest_monitoring_polls(search="a%b") == 1
    assert await db.count_latest_monitoring_polls(search="dev_") == 0

    # Pages do not overlap and together are the whole list.
    pages = [await db.get_latest_monitoring_polls(limit=100, offset=o) for o in (0, 100, 200)]
    assert [len(p) for p in pages] == [100, 100, HOSTS + 1 - 200]
    assert sum((_names(p) for p in pages), []) == _names(everything)


async def test_latest_polls_scope_narrows_list_search_and_total():
    w = await _world()
    east = [w["east"]]
    rows = await db.get_latest_monitoring_polls(limit=None, group_ids=east)
    assert {r["group_id"] for r in rows} == {w["east"]}
    assert len(rows) == HOSTS // 2 + 1
    assert await db.count_latest_monitoring_polls(group_ids=east) == HOSTS // 2 + 1
    # dev-249 is a west host: a scoped search finds nothing and counts nothing.
    assert await db.get_latest_monitoring_polls(search="dev-249", group_ids=east) == []
    assert await db.count_latest_monitoring_polls(search="dev-249", group_ids=east) == 0
    assert _names(await db.get_latest_monitoring_polls(search="dev-248", group_ids=east)) == ["dev-248.example.com"]
    assert await db.count_latest_monitoring_polls(search="dev-24", group_ids=east) == 5
    assert await db.count_latest_monitoring_polls(group_ids=[]) == 0
    assert await db.get_latest_monitoring_polls(group_ids=[]) == []


# ── Alerts ───────────────────────────────────────────────────────────────────


async def test_alerts_filters_page_and_total():
    w = await _world()
    open_alerts = await db.get_monitoring_alerts(acknowledged=False, limit=None)
    assert len(open_alerts) == HOSTS
    assert await db.count_monitoring_alerts(acknowledged=False) == HOSTS
    assert len(await db.get_monitoring_alerts(acknowledged=False)) == 200

    churn = await db.get_monitoring_alerts(acknowledged=False, metric="route_churn", limit=None)
    assert len(churn) == HOSTS // 2 and {a["metric"] for a in churn} == {"route_churn"}
    assert await db.count_monitoring_alerts(acknowledged=False, metric="route_churn") == HOSTS // 2
    assert await db.count_monitoring_alerts(acknowledged=False, severity="critical") == HOSTS // 10
    assert await db.count_monitoring_alerts(acknowledged=True) == HOSTS // 5

    # Search on the hostname, the message or the metric.
    by_host = await db.get_monitoring_alerts(acknowledged=False, search="dev-249.example")
    assert [a["host_id"] for a in by_host] == [w["ids"]["dev-249.example.com"]]
    assert await db.count_monitoring_alerts(search="old cpu") == HOSTS // 10
    assert await db.count_monitoring_alerts(acknowledged=False, search="ROUTE_CHURN") == HOSTS // 2
    # Wildcards are literal: no message holds a percent sign.
    assert await db.count_monitoring_alerts(search="%") == 0

    pages = [await db.get_monitoring_alerts(acknowledged=False, limit=100, offset=o) for o in (0, 100, 200)]
    ids = [a["id"] for p in pages for a in p]
    assert len(ids) == len(set(ids)) == HOSTS
    assert ids == [a["id"] for a in open_alerts]


async def _integration_alerts(w: dict) -> None:
    """Alerts raised by integrations on two hosts (dev-000 east, dev-001
    west), plus device alerts whose metric merely starts with a source's
    letters, one with an underscore where the space would be."""
    east, west = w["polled"][0], w["polled"][1]
    await _sql_many(
        """INSERT INTO monitoring_alerts (host_id, metric, message, severity, acknowledged, dedup_key)
           VALUES (?, ?, ?, ?, 0, ?)""",
        [
            (east, "meraki wireless", "APs went down in Lobby", "warning", "m1"),
            (west, "meraki appliance", "Uplink down at Branch-West", "critical", "m2"),
            (west, "cato connectivity", "Site disconnected", "warning", "c1"),
            (east, "merakix", "Not from Meraki", "info", "x1"),
            (east, "meraki_tag", "Not from Meraki either", "info", "x2"),
        ],
    )


async def test_alerts_source_keeps_one_integration():
    w = await _world()
    await _integration_alerts(w)
    meraki = await db.get_monitoring_alerts(source="meraki", limit=None)
    assert {a["metric"] for a in meraki} == {"meraki wireless", "meraki appliance"}
    assert await db.count_monitoring_alerts(source="meraki") == 2
    assert await db.count_monitoring_alerts(source="cato") == 1
    assert await db.count_monitoring_alerts(source="aws") == 0
    # The other filters, and the object scope, narrow it further.
    assert await db.count_monitoring_alerts(source="meraki", search="lobby") == 1
    assert await db.count_monitoring_alerts(source="meraki", severity="critical") == 1
    assert await db.count_monitoring_alerts(source="meraki", group_ids=[w["east"]]) == 1
    # A blank source keeps every alert.
    assert await db.count_monitoring_alerts(source="") == await db.count_monitoring_alerts()


async def test_alerts_scope_narrows_list_search_and_total():
    w = await _world()
    east = [w["east"]]
    east_hosts = {w["polled"][i] for i in range(0, HOSTS, 2)}
    rows = await db.get_monitoring_alerts(limit=None, group_ids=east)
    assert rows and {a["host_id"] for a in rows} <= east_hosts
    assert await db.count_monitoring_alerts(group_ids=east) == len(rows)
    # Every east host has an even index: no route churn alert is in scope.
    assert await db.count_monitoring_alerts(metric="route_churn", group_ids=east) == 0
    assert await db.get_monitoring_alerts(metric="route_churn", group_ids=east) == []
    assert await db.count_monitoring_alerts(search="dev-249", group_ids=east) == 0
    assert await db.count_monitoring_alerts(acknowledged=False, severity="critical", group_ids=east) == HOSTS // 10
    assert await db.count_monitoring_alerts(acknowledged=True, search="old", group_ids=east) == HOSTS // 10
    assert await db.count_monitoring_alerts(group_ids=[]) == 0


# ── HTTP ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    app_module._dashboard_cache.clear()
    request.addfinalizer(app_module._dashboard_cache.clear)
    return admin_client(monkeypatch, request)


def _world_sync(admin: CsrfClient) -> dict:
    """``_world`` once the app (``admin``) is up."""
    assert admin is not None
    return asyncio.run(_world())


def test_polls_endpoint_bare_array_and_with_total(admin):
    _world_sync(admin)
    bare = admin.get("/api/monitoring/polls")
    assert bare.status_code == 200, bare.text
    assert isinstance(bare.json(), list) and len(bare.json()) == 200

    page = admin.get("/api/monitoring/polls", params={"q": "dev-249", "with_total": "true"}).json()
    assert page["total"] == 1 and _names(page["polls"]) == ["dev-249.example.com"]
    second = admin.get("/api/monitoring/polls", params={"offset": 200, "with_total": "true"}).json()
    assert second["total"] == HOSTS + 1 and len(second["polls"]) == HOSTS + 1 - 200
    assert admin.get("/api/monitoring/polls", params={"q": "x" * 201}).status_code == 422
    assert admin.get("/api/monitoring/polls", params={"offset": -1}).status_code == 422


def _csv_rows(response) -> list[list[str]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "devices.csv" in response.headers["content-disposition"]
    return list(csv.reader(io.StringIO(response.text)))


def test_polls_export_holds_every_matching_host_across_pages(admin):
    _world_sync(admin)
    rows = _csv_rows(admin.get("/api/monitoring/polls/export"))
    header, body = rows[0], rows[1:]
    assert header[:3] == ["Hostname", "IP address", "Device type"]
    # Past one list page (200), each host once, in list order; the export's own paging is in the test below.
    names = [r[0] for r in body]
    assert len(names) == HOSTS + 1 and len(set(names)) == len(names) and names == sorted(names)
    assert names == _names(admin.get("/api/monitoring/polls", params={"limit": 10000}).json())

    # The same search and filters as the list: the export is the matching rows.
    found = _csv_rows(admin.get("/api/monitoring/polls/export", params={"q": "dev-24"}))[1:]
    assert (
        len(found)
        == 10
        == admin.get("/api/monitoring/polls", params={"q": "dev-24", "with_total": "true"}).json()["total"]
    )
    flagged = _csv_rows(admin.get("/api/monitoring/polls/export", params={"problems": "true"}))[1:]
    listed = admin.get(
        "/api/monitoring/polls", params={"problems": "true", "with_total": "true", "limit": 10000}
    ).json()
    assert [r[0] for r in flagged] == _names(listed["polls"]) and len(flagged) == listed["total"]
    # Never polled hosts only with all_hosts, as in the list.
    everyone = _csv_rows(admin.get("/api/monitoring/polls/export", params={"all_hosts": "true"}))[1:]
    listed_all = admin.get(
        "/api/monitoring/polls", params={"all_hosts": "true", "with_total": "true", "limit": 10000}
    ).json()
    assert [r[0] for r in everyone].count("unpolled.example.com") == 1
    assert [r[0] for r in everyone] == _names(listed_all["polls"]) and len(everyone) == listed_all["total"] > HOSTS + 1
    assert admin.get("/api/monitoring/polls/export", params={"down": "bogus"}).status_code == 422


@pytest.mark.parametrize("page_size", [100, 251, 7])
def test_polls_export_pages_through_every_host_once(admin, monkeypatch, page_size):
    """With the export page below the row count (and one dividing it exactly,
    so the last fetch is empty) each host still appears once, in list order."""
    from netcontrol.routes import monitoring

    _world_sync(admin)
    monkeypatch.setattr(monitoring, "_POLL_EXPORT_PAGE", page_size)
    for params in ({}, {"all_hosts": "true"}, {"problems": "true"}, {"q": "dev-2"}):
        listed = admin.get("/api/monitoring/polls", params={**params, "with_total": "true", "limit": 10000}).json()
        names = [r[0] for r in _csv_rows(admin.get("/api/monitoring/polls/export", params=params))[1:]]
        assert names == _names(listed["polls"]), params
        assert len(names) == len(set(names)) == listed["total"] > 0


def test_polls_export_problems_scores_the_hosts_once(admin, monkeypatch):
    """The flagged set is computed once for the whole export, not per page."""
    from netcontrol import host_health
    from netcontrol.routes import monitoring

    _world_sync(admin)
    monkeypatch.setattr(monitoring, "_POLL_EXPORT_PAGE", 3)
    calls = []
    real = host_health.health_for_hosts

    async def counting(*args, **kwargs):
        calls.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(host_health, "health_for_hosts", counting)
    names = [r[0] for r in _csv_rows(admin.get("/api/monitoring/polls/export", params={"problems": "true"}))[1:]]
    assert len(names) > 3  # several pages
    assert len(calls) == 1


def test_polls_export_escapes_cells(admin):
    w = _world_sync(admin)
    asyncio.run(
        _sql_many(
            "UPDATE hosts SET hostname = ? WHERE id = ?",
            [('=cmd|"x", y\nz.example.com', w["ids"]["dev-001.example.com"])],
        )
    )
    rows = _csv_rows(admin.get("/api/monitoring/polls/export", params={"q": "cmd"}))
    assert len(rows) == 2
    # Quotes, comma and line break survive a CSV reader; the formula is defused.
    assert rows[1][0] == '\'=cmd|"x", y\nz.example.com'


def test_polls_export_is_scoped_to_what_the_caller_may_read(admin):
    w = _world_sync(admin)
    east_hosts = len([i for i in range(0, HOSTS, 2)]) + 1
    user = user_client(admin, "east-exporter", features=["dashboard", "monitoring"], read_groups=[w["east"]])
    rows = _csv_rows(user.get("/api/monitoring/polls/export"))[1:]
    assert len(rows) == east_hosts
    assert not any(r[0] == "dev-001.example.com" for r in rows)
    assert _csv_rows(user.get("/api/monitoring/polls/export", params={"q": "dev-249"}))[1:] == []
    # A caller without the monitoring feature gets nothing.
    other = user_client(admin, "no-monitoring", features=["dashboard"], read_groups=[w["east"]])
    assert other.get("/api/monitoring/polls/export").status_code == 403


def _alert_csv(response) -> list[list[str]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "alerts.csv" in response.headers["content-disposition"]
    return list(csv.reader(io.StringIO(response.text)))


def _alert_ids(rows: list[list[str]]) -> list[int]:
    assert rows[0][:4] == ["Alert ID", "Created", "Last seen", "Severity"]
    return [int(r[0]) for r in rows[1:]]


def test_alerts_export_matches_the_list_for_every_filter(admin):
    w = _world_sync(admin)
    asyncio.run(_integration_alerts(w))
    cases = [
        {},
        {"acknowledged": "false"},
        {"state": "unresolved"},
        {"severity": "critical"},
        {"q": "dev-24"},
        {"metric": "route_churn"},
        {"source": "meraki"},
        {"host_id": w["polled"][0]},
        {"owner": "nobody-owns-this"},
        {"unowned": "true"},
        {"acknowledged": "false", "severity": "critical", "q": "cpu"},
    ]
    for params in cases:
        listed = admin.get("/api/monitoring/alerts", params={**params, "limit": 10000, "with_total": "true"}).json()
        exported = _alert_ids(_alert_csv(admin.get("/api/monitoring/alerts/export", params=params)))
        assert exported == [a["id"] for a in listed["alerts"]], params
        assert len(exported) == len(set(exported)) == listed["total"], params
    # The export is not the whole table when a filter is on, and passes the page of 200.
    assert (
        0
        < len(_alert_ids(_alert_csv(admin.get("/api/monitoring/alerts/export", params={"severity": "critical"}))))
        < HOSTS
    )
    assert len(_alert_ids(_alert_csv(admin.get("/api/monitoring/alerts/export")))) > 200
    # The same validation as the list.
    assert admin.get("/api/monitoring/alerts/export", params={"state": "bogus"}).status_code == 422
    assert admin.get("/api/monitoring/alerts/export", params={"subject_kind": "probe"}).status_code == 400


@pytest.mark.parametrize("page_size", [100, 251, 7])
def test_alerts_export_pages_through_every_alert_once(admin, monkeypatch, page_size):
    from netcontrol.routes import monitoring

    _world_sync(admin)
    monkeypatch.setattr(monitoring, "_ALERT_EXPORT_PAGE", page_size)
    listed = admin.get("/api/monitoring/alerts", params={"limit": 10000, "with_total": "true"}).json()
    exported = _alert_ids(_alert_csv(admin.get("/api/monitoring/alerts/export")))
    assert exported == [a["id"] for a in listed["alerts"]]
    assert len(exported) == len(set(exported)) == listed["total"] > 0


def test_alerts_export_is_scoped_and_escapes_cells(admin):
    w = _world_sync(admin)
    asyncio.run(
        _sql_many(
            "UPDATE monitoring_alerts SET message = ? WHERE host_id = ? AND dedup_key = ?",
            [('=HYPERLINK("x"), y\nz', w["polled"][0], "k0")],
        )
    )
    rows = _alert_csv(admin.get("/api/monitoring/alerts/export", params={"q": "HYPERLINK"}))
    assert len(rows) == 2
    assert rows[1][rows[0].index("Message")] == '\'=HYPERLINK("x"), y\nz'
    east = {w["polled"][i] for i in range(0, HOSTS, 2)}
    user = user_client(admin, "east-alert-exporter", features=["dashboard", "monitoring"], read_groups=[w["east"]])
    exported = _alert_ids(_alert_csv(user.get("/api/monitoring/alerts/export")))
    listed = user.get("/api/monitoring/alerts", params={"limit": 10000}).json()
    assert exported == [a["id"] for a in listed] and exported
    assert {a["host_id"] for a in listed} <= east
    assert _alert_csv(user.get("/api/monitoring/alerts/export", params={"q": "dev-249"}))[1:] == []
    other = user_client(admin, "no-monitoring-alerts", features=["dashboard"], read_groups=[w["east"]])
    assert other.get("/api/monitoring/alerts/export").status_code == 403


def test_alerts_endpoint_bare_array_and_with_total(admin):
    _world_sync(admin)
    bare = admin.get("/api/monitoring/alerts", params={"acknowledged": "false"})
    assert isinstance(bare.json(), list) and len(bare.json()) == 200
    page = admin.get(
        "/api/monitoring/alerts",
        params={"acknowledged": "false", "metric": "route_churn", "q": "dev-24", "with_total": "true"},
    ).json()
    assert page["total"] == 5 and {a["metric"] for a in page["alerts"]} == {"route_churn"}
    older = admin.get(
        "/api/monitoring/alerts", params={"acknowledged": "false", "offset": 200, "with_total": "true"}
    ).json()
    assert older["total"] == HOSTS and len(older["alerts"]) == HOSTS - 200


def test_alerts_endpoint_source_filter(admin):
    w = _world_sync(admin)
    asyncio.run(_integration_alerts(w))
    page = admin.get("/api/monitoring/alerts", params={"source": "meraki", "with_total": "true"}).json()
    assert page["total"] == 2 and {a["metric"] for a in page["alerts"]} == {"meraki wireless", "meraki appliance"}
    cato = admin.get("/api/monitoring/alerts", params={"source": "cato", "q": "disconnected"}).json()
    assert [a["metric"] for a in cato] == ["cato connectivity"]
    assert admin.get("/api/monitoring/alerts", params={"source": "Meraki!"}).status_code == 422
    assert admin.get("/api/monitoring/alerts", params={"source": "x" * 33}).status_code == 422


def test_scoped_caller_sees_and_counts_only_their_groups(admin):
    w = _world_sync(admin)
    east_hosts = {w["polled"][i] for i in range(0, HOSTS, 2)} | {w["ids"]["lab_a%b.example.com"]}
    user = user_client(admin, "east-viewer", features=["dashboard", "monitoring"], read_groups=[w["east"]])

    polls = user.get("/api/monitoring/polls", params={"limit": 10000, "with_total": "true"}).json()
    assert polls["total"] == len(east_hosts) and {p["host_id"] for p in polls["polls"]} == east_hosts
    found = user.get("/api/monitoring/polls", params={"q": "dev-249", "with_total": "true"}).json()
    assert found == {"polls": [], "total": 0}
    assert user.get("/api/monitoring/polls", params={"q": "dev-24", "with_total": "true"}).json()["total"] == 5

    alerts = user.get("/api/monitoring/alerts", params={"limit": 10000, "with_total": "true"}).json()
    assert alerts["alerts"] and {a["host_id"] for a in alerts["alerts"]} <= east_hosts
    assert alerts["total"] == len(alerts["alerts"])
    churn = user.get("/api/monitoring/alerts", params={"metric": "route_churn", "with_total": "true"}).json()
    assert churn == {"alerts": [], "total": 0}
    critical = user.get(
        "/api/monitoring/alerts",
        params={"acknowledged": "false", "severity": "critical", "q": "cpu", "with_total": "true"},
    ).json()
    assert critical["total"] == HOSTS // 10

    # The dashboard: every polled host in scope, none outside it.
    board = user.get("/api/dashboard").json()
    assert {d["host_id"] for d in board["device_health"]} == east_hosts
    assert board["critical_open_alerts"] == HOSTS // 10


def test_dashboard_device_health_holds_every_polled_host(admin):
    w = _world_sync(admin)
    board = admin.get("/api/dashboard")
    assert board.status_code == 200, board.text
    body = board.json()
    assert {d["host_id"] for d in body["device_health"]} == set(w["polled"])
    assert len(body["open_alerts"]) == 50
    assert body["critical_open_alerts"] == HOSTS // 10


# ── Alerts by rule (Configure > Rules) ──────────────────────────────────────


async def _sql_one(query: str, params: tuple = ()) -> int:
    conn = await db.get_db()
    try:
        cursor = await conn.execute(query, params)
        await conn.commit()
        return cursor.lastrowid
    finally:
        await conn.close()


async def _rule(name: str, metric: str) -> int:
    await _sql_one("INSERT INTO alert_rules (name, metric, operator, value) VALUES (?, ?, '>=', 90)", (name, metric))
    conn = await db.get_db(read_only=True)
    try:
        cursor = await conn.execute("SELECT id FROM alert_rules WHERE name = ?", (name,))
        return int((await cursor.fetchone())[0])
    finally:
        await conn.close()


async def _rule_world() -> dict:
    """Groups east and west, a host in each; rule ``cpu-high`` raised two
    open alerts on east and one on west, plus an acknowledged one; rule
    ``mem-high`` none; a syslog rule's alert (no rule id) on west and one
    route churn alert on east."""
    east = await db.create_group("east")
    west = await db.create_group("west")
    east_host = await db.add_host(east, "edge-a.example.com", "192.0.2.10")
    west_host = await db.add_host(west, "edge-b.example.com", "198.51.100.10")
    cpu = await _rule("cpu-high", "cpu")
    mem = await _rule("mem-high", "memory")
    rows = [
        (east_host, cpu, "cpu", 0, "c1"),
        (east_host, cpu, "cpu", 0, "c2"),
        (west_host, cpu, "cpu", 0, "c3"),
        (east_host, cpu, "cpu", 1, "c4"),
        (west_host, None, "syslog_link_down", 0, "s1"),
        (east_host, None, "route_churn", 0, "r1"),
    ]
    for host_id, rule_id, metric, acked, key in rows:
        await _sql_one(
            """INSERT INTO monitoring_alerts (host_id, rule_id, metric, message, acknowledged, dedup_key)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (host_id, rule_id, metric, f"{metric} alert", acked, key),
        )
    return {"east": east, "west": west, "cpu": cpu, "mem": mem}


async def test_counts_by_rule_and_metric_in_scope():
    w = await _rule_world()
    counts = await db.count_open_alerts_by_rule()
    assert counts["by_rule"] == {str(w["cpu"]): 3}
    assert counts["by_metric"] == {"syslog_link_down": 1, "route_churn": 1}
    east = await db.count_open_alerts_by_rule(group_ids=[w["east"]])
    assert east == {"by_rule": {str(w["cpu"]): 2}, "by_metric": {"route_churn": 1}}
    assert await db.count_open_alerts_by_rule(group_ids=[]) == {"by_rule": {}, "by_metric": {}}


async def test_alert_list_count_and_ack_matching_by_rule():
    w = await _rule_world()
    rows = await db.get_monitoring_alerts(rule_id=w["cpu"], acknowledged=False, limit=None)
    assert len(rows) == 3 and {r["rule_name"] for r in rows} == {"cpu-high"}
    assert await db.count_monitoring_alerts(rule_id=w["cpu"]) == 4
    assert await db.count_monitoring_alerts(rule_id=w["mem"]) == 0
    assert (await db.acknowledge_matching_alerts("tester", rule_id=w["cpu"], group_ids=[w["east"]]))[0] == 2
    assert await db.count_monitoring_alerts(rule_id=w["cpu"], acknowledged=False) == 1
    # Other rules' and rule-less alerts are untouched.
    assert (await db.count_open_alerts_by_rule())["by_metric"] == {"syslog_link_down": 1, "route_churn": 1}


def test_alert_endpoints_by_rule_admin_and_scoped(admin):
    w = asyncio.run(_rule_world())
    counts = admin.get("/api/monitoring/alert-counts/by-rule")
    assert counts.status_code == 200, counts.text
    assert counts.json()["by_rule"] == {str(w["cpu"]): 3}
    page = admin.get(
        "/api/monitoring/alerts", params={"rule_id": w["cpu"], "acknowledged": "false", "with_total": "true"}
    ).json()
    assert page["total"] == 3 and {a["rule_id"] for a in page["alerts"]} == {w["cpu"]}
    assert admin.get("/api/monitoring/alerts", params={"rule_id": 0}).status_code == 422

    user = user_client(admin, "east-viewer", features=["monitoring"], read_groups=[w["east"]])
    scoped = user.get("/api/monitoring/alert-counts/by-rule").json()
    assert scoped == {"by_rule": {str(w["cpu"]): 2}, "by_metric": {"route_churn": 1}}
    listed = user.get("/api/monitoring/alerts", params={"rule_id": w["cpu"], "with_total": "true"}).json()
    assert listed["total"] == 3  # two open and the acknowledged one, all on east

    # Without the monitoring feature the counts are refused like the list.
    outsider = user_client(admin, "no-monitoring", features=["dashboard"])
    assert outsider.get("/api/monitoring/alert-counts/by-rule").status_code == 403
    assert outsider.get("/api/monitoring/alerts").status_code == 403


def test_alerts_export_holds_only_the_newest_rows_up_to_the_cap(admin, monkeypatch):
    from netcontrol.routes import monitoring

    _world_sync(admin)
    monkeypatch.setattr(monitoring, "_ALERT_EXPORT_PAGE", 7)
    monkeypatch.setattr(monitoring, "ALERT_EXPORT_MAX_ROWS", 20)
    listed = admin.get("/api/monitoring/alerts", params={"limit": 10000}).json()
    exported = _alert_ids(_alert_csv(admin.get("/api/monitoring/alerts/export")))
    assert len(listed) > 20
    assert exported == [a["id"] for a in listed][:20]


async def test_alerts_list_max_id_is_a_stable_window():
    w = await _world()
    first = await db.get_monitoring_alerts(None, None, None, 5)
    top = max(a["id"] for a in first)
    await _sql_many(
        """INSERT INTO monitoring_alerts (host_id, metric, message, severity, acknowledged, dedup_key)
           VALUES (?, 'late', 'raised during export', 'info', 0, 'late')""",
        [(w["polled"][0],)],
    )
    page = await db.get_monitoring_alerts(None, None, None, 5, offset=5, max_id=top)
    assert all(a["id"] <= top for a in page)
    unbounded = await db.get_monitoring_alerts(None, None, None, 5)
    assert unbounded[0]["id"] > top
    assert [a["id"] for a in await db.get_monitoring_alerts(None, None, None, 5, max_id=top)] == [a["id"] for a in first]
