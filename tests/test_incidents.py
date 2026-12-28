"""One incident for one event (``netcontrol.incidents``, ``routes.db.incidents``).

* site     - alerts of one site within the window share one incident, opened
             by the second; its notice replaces that alert's own, later
             alerts join without one unless worse; a stale incident is not
             joined; a host with no site and no root cause is in none
* root     - an alert behind a down root cause opens an incident alone, under
             the root cause's site (or the root cause itself); the root's
             host down joins it whenever it comes; a neighbor alert about the
             dead host joins it
* close    - an incident resolves when all its alerts are resolved, not
             while one is acknowledged; old resolved ones are pruned
* off      - incidents off: no grouping, every alert notified
* api      - the list (counts, open filter), the incident page and the
             alert detail's incident; a scoped user sees only its hosts'
* notice   - the title, webhook event and email note of an incident notice

Every name and address below is invented test data.
"""

from __future__ import annotations

import netcontrol.incidents as incidents
import netcontrol.routes.notification_channels as nc
import netcontrol.routes.state as state
import pytest
import routes.database as db_module
import routes.db.monitoring as db_monitoring
from netcontrol import neighbor_alerts

from mcp_helpers import admin_client, user_client


@pytest.fixture
def sent(monkeypatch) -> list[dict]:
    """The notices handed to the alert-created hook, with grouping on."""
    events: list[dict] = []

    async def _hook(alert: dict) -> None:
        events.append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", incidents.group_new_alert)
    monkeypatch.setitem(state.MONITORING_CONFIG, "incidents_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "incident_window_minutes", 10)
    return events


async def _sql(sql: str, params: tuple = ()) -> None:
    conn = await db_module.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


async def _site(name: str) -> int:
    await db_module.init_db()
    return int((await db_module.create_geo_site(name))["id"])


async def _host(name: str, ip: str, site_id: int | None = None, group: str = "grp-inc") -> int:
    await db_module.init_db()
    groups = {g["name"]: g["id"] for g in await db_module.get_all_groups()}
    group_id = groups.get(group) or await db_module.create_group(group)
    host_id = await db_module.add_host(group_id, name, ip)
    if site_id is not None:
        await _sql("UPDATE hosts SET site_id = ? WHERE id = ?", (site_id, host_id))
    return host_id


async def _alert(host_id: int, metric: str = "cpu", severity: str = "warning", **kw) -> int:
    return await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type=kw.pop("alert_type", "threshold"),
        metric=metric,
        message=kw.pop("message", f"{metric} high"),
        severity=severity,
        hostname=kw.pop("hostname", f"host-{host_id}"),
        **kw,
    )


async def _incident_of(alert_id: int) -> int | None:
    row = await db_module.get_monitoring_alert(alert_id)
    return row.get("incident_id") if row else None


def _own(events: list[dict]) -> list[int]:
    return [e["alert_id"] for e in events if e.get("event") is None]


def _incident_notices(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("event") == "incident"]


# ── site ─────────────────────────────────────────────────────────────────────


async def test_alerts_of_one_site_share_one_incident_with_one_notice(sent):
    site = await _site("Branch North")
    a = await _host("sw-n-1", "192.0.2.11", site)
    b = await _host("sw-n-2", "192.0.2.12", site)
    c = await _host("sw-n-3", "192.0.2.13", site)

    first = await _alert(a)
    assert await _incident_of(first) is None
    assert _own(sent) == [first]

    second = await _alert(b, "memory")
    incident_id = await _incident_of(second)
    assert incident_id is not None and await _incident_of(first) == incident_id
    # The second alert's own notice is replaced by the incident's.
    assert _own(sent) == [first]
    [notice] = _incident_notices(sent)
    assert notice["incident_id"] == incident_id and notice["incident_alerts"] == 2
    assert notice["incident_title"] == "Alerts at Branch North"
    assert notice["alert_id"] == second

    # A third joins quietly; a worse one joins and is heard.
    third = await _alert(c, "interface_down")
    assert await _incident_of(third) == incident_id
    worse = await _alert(c, "temperature", severity="critical")
    assert await _incident_of(worse) == incident_id
    assert _own(sent) == [first, worse]
    assert len(_incident_notices(sent)) == 1

    row = await db_module.get_incident(incident_id)
    assert row["alert_count"] == 4 and row["alerts"] == 4 and row["hosts"] == 3
    assert row["severity"] == "critical" and row["state"] == "open"
    assert row["site_name"] == "Branch North"


async def test_a_stale_incident_is_not_joined(sent):
    site = await _site("Branch South")
    a = await _host("sw-s-1", "192.0.2.21", site)
    b = await _host("sw-s-2", "192.0.2.22", site)
    first, second = await _alert(a), await _alert(b)
    incident_id = await _incident_of(second)
    assert incident_id is not None
    # An hour later, past the window: a new alert starts afresh.
    await _sql("UPDATE monitoring_incidents SET last_alert_at = datetime('now', '-60 minutes')")
    await _sql("UPDATE monitoring_alerts SET created_at = datetime('now', '-60 minutes')")
    late = await _alert(a, "memory")
    assert await _incident_of(late) is None
    assert first in _own(sent) and late in _own(sent)


async def test_a_host_with_no_site_and_no_root_cause_is_in_no_incident(sent):
    a = await _host("lone-1", "192.0.2.31")
    b = await _host("lone-2", "192.0.2.32")
    ids = [await _alert(a), await _alert(b)]
    assert [await _incident_of(i) for i in ids] == [None, None]
    assert _own(sent) == ids


# ── root cause ───────────────────────────────────────────────────────────────


async def test_alerts_behind_a_down_root_cause_share_its_incident(sent):
    core = await _host("core-1", "192.0.2.41")
    edge = await _host("edge-1", "192.0.2.42")
    edge2 = await _host("edge-2", "192.0.2.43")
    # The host behind comes first: it opens the incident alone.
    behind = await _alert(
        edge, "host_unreachable", "info", alert_type="status", notify=False, root_host_id=core, hostname="edge-1"
    )
    incident_id = await _incident_of(behind)
    assert incident_id is not None
    [notice] = _incident_notices(sent)
    assert notice["incident_title"] == "core-1 down"
    # Long after the window, the root cause's host down still joins.
    await _sql("UPDATE monitoring_incidents SET last_alert_at = datetime('now', '-60 minutes')")
    down = await _alert(core, "host_down", "critical", alert_type="status", root_host_id=core, hostname="core-1")
    assert await _incident_of(down) == incident_id
    # Worse than the incident was (info): heard.
    assert _own(sent) == [down]
    behind2 = await _alert(edge2, "host_unreachable", "info", alert_type="status", notify=False, root_host_id=core)
    assert await _incident_of(behind2) == incident_id
    row = await db_module.get_incident(incident_id)
    assert row["cause"] == "root_cause" and row["root_host_id"] == core and row["root_hostname"] == "core-1"
    assert row["severity"] == "critical" and row["alert_count"] == 3


async def test_a_root_cause_groups_under_its_site(sent):
    site = await _site("Hub East")
    other = await _site("Spoke West")
    core = await _host("hub-core", "192.0.2.51", site)
    spoke = await _host("spoke-1", "192.0.2.52", other)
    local = await _host("hub-sw", "192.0.2.53", site)
    behind = await _alert(spoke, "host_unreachable", "info", alert_type="status", notify=False, root_host_id=core)
    incident_id = await _incident_of(behind)
    row = await db_module.get_incident(incident_id)
    assert row["group_key"] == f"site:{site}" and row["title"] == "hub-core down at Hub East"
    # Another alert at the root cause's site joins it.
    assert await _incident_of(await _alert(local)) == incident_id


async def test_a_neighbor_alert_about_the_dead_host_joins_its_incident(sent, monkeypatch):
    core = await _host("core-n", "192.0.2.61")
    nbr = await _host("dist-n", "192.0.2.62")
    behind = await _host("acc-n", "192.0.2.63")
    await _alert(core, "host_down", "critical", alert_type="status", root_host_id=core)
    first = await _alert(behind, "host_unreachable", "info", alert_type="status", notify=False, root_host_id=core)
    incident_id = await _incident_of(first)
    assert incident_id is not None

    async def _subjects(alert):
        return {core} if alert.get("host_id") == nbr else set()

    monkeypatch.setattr(neighbor_alerts, "subjects", _subjects)
    neighbor = await _alert(nbr, "interface_down", message="1 interface(s) down: Gi0/1")
    assert await _incident_of(neighbor) == incident_id


# ── close ────────────────────────────────────────────────────────────────────


async def test_an_incident_resolves_when_its_alerts_are_resolved(sent):
    site = await _site("Branch Close")
    a = await _host("sw-c-1", "192.0.2.71", site)
    b = await _host("sw-c-2", "192.0.2.72", site)
    first, second = await _alert(a), await _alert(b)
    incident_id = await _incident_of(second)

    await db_module.resolve_alerts_by_operator([first], "alice")
    await db_module.acknowledge_monitoring_alert(second, "alice")
    assert await incidents.close_finished() == 0
    assert (await db_module.get_incident(incident_id))["state"] == "open"

    await db_module.resolve_alerts_by_operator([second], "alice")
    assert await incidents.close_finished() == 1
    row = await db_module.get_incident(incident_id)
    assert row["state"] == "resolved" and row["resolved_at"] and row["unresolved_alerts"] == 0

    # Pruned once resolved longer ago than the retention.
    assert await db_module.delete_old_incidents(30) == 0
    await _sql("UPDATE monitoring_incidents SET resolved_at = datetime('now', '-40 days')")
    assert await db_module.delete_old_incidents(30) == 1
    assert await _incident_of(first) is None


# ── off ──────────────────────────────────────────────────────────────────────


async def test_incidents_off_groups_nothing(sent, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "incidents_enabled", False)
    site = await _site("Branch Off")
    ids = [await _alert(await _host(f"sw-o-{i}", f"192.0.2.8{i}", site)) for i in range(2)]
    assert [await _incident_of(i) for i in ids] == [None, None]
    assert _own(sent) == ids


def test_settings_keep_the_window_in_bounds():
    cfg = state._sanitize_monitoring_config({"incident_window_minutes": 9999, "incidents_enabled": False})
    assert cfg["incident_window_minutes"] == 240 and cfg["incidents_enabled"] is False
    assert state._sanitize_monitoring_config({"incident_window_minutes": 0})["incident_window_minutes"] == 1


# ── api ──────────────────────────────────────────────────────────────────────


def test_incident_api_lists_and_shows_scoped(monkeypatch, request):
    import asyncio

    admin = admin_client(monkeypatch, request)
    monkeypatch.setitem(state.MONITORING_CONFIG, "incidents_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "incident_window_minutes", 10)

    async def _setup() -> tuple[int, int, int]:
        site = await _site("Campus API")
        a = await _host("api-sw-1", "198.51.100.11", site, group="grp-api-a")
        b = await _host("api-sw-2", "198.51.100.12", site, group="grp-api-b")
        first = await _alert(a)
        second = await _alert(b)
        return first, second, int(await _incident_of(second))

    first, second, incident_id = asyncio.run(_setup())

    listed = admin.get("/api/monitoring/incidents")
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["total"] == 1 and body["open"] == 1 and body["all"] == 1
    [row] = body["incidents"]
    assert row["id"] == incident_id and row["alerts"] == 2 and row["title"] == "Alerts at Campus API"
    assert admin.get("/api/monitoring/incidents?state=resolved").json()["total"] == 0
    assert admin.get("/api/monitoring/incidents?state=bogus").status_code == 422

    page = admin.get(f"/api/monitoring/incidents/{incident_id}").json()
    assert page["incident"]["id"] == incident_id
    assert sorted(a["id"] for a in page["alerts"]) == sorted([first, second])
    assert all("reason" in a for a in page["alerts"])
    assert page["incident"]["root_ip_address"] == ""  # a site incident with no root cause
    assert admin.get("/api/monitoring/incidents/999999").status_code == 404

    detail = admin.get(f"/api/monitoring/alerts/{first}").json()
    assert detail["alert"]["incident_id"] == incident_id and detail["incident"]["id"] == incident_id

    groups = {g["name"]: g["id"] for g in asyncio.run(db_module.get_all_groups())}
    scoped = user_client(admin, "inc-reader", features=["monitoring"], read_groups=[groups["grp-api-a"]])
    seen = scoped.get("/api/monitoring/incidents").json()
    assert seen["total"] == 1 and seen["incidents"][0]["alerts"] == 1
    page = scoped.get(f"/api/monitoring/incidents/{incident_id}").json()
    assert [a["id"] for a in page["alerts"]] == [first]

    other = user_client(admin, "inc-none", features=["monitoring"], read_groups=[])
    assert other.get("/api/monitoring/incidents").json()["total"] == 0
    assert other.get(f"/api/monitoring/incidents/{incident_id}").status_code == 404

    # A root cause device in a group the scoped user may not read, with an
    # alert behind it on a device they may: the incident shows, its address not.
    async def _behind_root() -> tuple[int, int]:
        core = await _host("api-core-1", "198.51.100.13", group="grp-api-b")
        edge = await _host("api-edge-1", "198.51.100.14", group="grp-api-a")
        behind = await _alert(
            edge, "host_unreachable", "info", alert_type="status", notify=False, root_host_id=core
        )
        return core, int(await _incident_of(behind))

    core, root_incident_id = asyncio.run(_behind_root())
    for client, address in ((admin, "198.51.100.13"), (scoped, "")):
        resp = client.get(f"/api/monitoring/incidents/{root_incident_id}")
        assert resp.status_code == 200, resp.text
        shown = resp.json()["incident"]
        assert shown["root_host_id"] == core
        assert shown["root_ip_address"] == address


# ── notice───────────────────────────────────────────────────────────────────


def test_an_incident_notice_reads_as_one():
    notice = {
        "event": "incident",
        "alert_id": 7,
        "host_id": 3,
        "hostname": "core-1 down at Branch North",
        "metric": "incident",
        "severity": "critical",
        "incident_id": 12,
        "incident_title": "core-1 down at Branch North",
        "incident_alerts": 5,
        "incident_path": "/monitoring/incidents/12",
        "message": "Incident 12",
    }
    assert nc.alert_summary(notice) == "[Plexus][CRITICAL INCIDENT] core-1 down at Branch North: 5 alerts"
    hook = nc.format_webhook(notice)
    assert hook["event"] == "monitoring.incident" and hook["incident_id"] == 12 and hook["incident_alerts"] == 5
    assert ("State", "Incident 12, 5 alert(s)") in nc.alert_facts(notice)
    assert nc.is_incident(notice) and not nc.is_incident({"event": "resolved"})
