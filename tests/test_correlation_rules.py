"""Correlation rules: the user says which two alerts share one incident
(``netcontrol.correlation_rules``, ``routes.db.incidents``).

* check     - what a rule needs
* relations - the same device, linked devices (either side found the link)
              and the same site; devices that are not so related stay apart
* window    - in it, past it, either order; an alert resolved meanwhile
              counts, one whose incident is over does not
* built-in  - with no rule or no partner the site grouping is as before; a
              rule names the incident its partner is in; a root cause's later
              alerts find it; the first rule decides
* change    - off, changed or deleted: incidents already made stay
* replay    - relations, window, resolved incidents, counts
* api       - kept, checked, tested over 7 days, Modify, scope and audit

Every name and address below is invented test data.
"""

from __future__ import annotations

import netcontrol.incidents as incidents
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import correlation_rules as engine

from mcp_helpers import admin_client, user_client
from test_incidents import _alert, _host, _incident_of, _site, _sql

RULES = "/api/monitoring/correlation-rules"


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


def _fields(relation: str = "same_device", **changes) -> dict:
    return {
        "title": "Uplink lost",
        "alert_a": "interface_down",
        "alert_b": "bgp_down",
        "relation": relation,
        "window_minutes": 5,
        **changes,
    }


async def _rule(relation: str = "same_device", **changes) -> dict:
    await db.init_db()
    return await db.create_correlation_rule(**engine.clean_rule(_fields(relation, **changes)))


async def _link(source: int, target: int, protocol: str = "lldp") -> None:
    await _sql(
        """INSERT INTO topology_links (source_host_id, source_ip, source_interface, target_host_id,
                                       target_device_name, target_interface, protocol)
           VALUES (?, '192.0.2.1', 'Gi0/1', ?, ?, 'Gi0/2', ?)""",
        (source, target, f"host-{target}", protocol),
    )


async def _raised_ago(alert_id: int, minutes: float) -> None:
    await _sql(
        "UPDATE monitoring_alerts SET created_at = datetime('now', '-' || ? || ' seconds') WHERE id = ?",
        (str(int(minutes * 60)), alert_id),
    )


async def _pair(host_a: int, host_b: int, minutes_apart: float = 0) -> tuple[int | None, int | None]:
    """Alert A on one host, then B on the other: the incident of each."""
    first = await _alert(host_a, "interface_down")
    if minutes_apart:
        await _raised_ago(first, minutes_apart)
    second = await _alert(host_b, "bgp_down")
    return await _incident_of(first), await _incident_of(second)


# ── check ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "bad",
    [
        {"title": "  "},
        {"title": "x" * 201},
        {"alert_a": " "},
        {"alert_b": ""},
        {"relation": "same_rack"},
        {"window_minutes": 0},
        {"window_minutes": 1441},
    ],
)
def test_a_rule_needs_a_title_two_alerts_a_relation_and_a_window(bad):
    with pytest.raises(ValueError):
        engine.clean_rule(_fields(**bad))


def test_a_rule_is_tidied_and_names_the_partner_of_each_alert():
    rule = engine.clean_rule(_fields(title="  Uplink   lost ", alert_a=" Interface_Down "))
    assert rule["title"] == "Uplink lost" and rule["alert_a"] == "Interface_Down"
    assert engine.partner_names(rule, {"interface_down", "status"}) == {"bgp_down"}
    assert engine.partner_names(rule, {"bgp_down"}) == {"interface_down"}
    assert engine.partner_names(rule, {"cpu"}) == set()


# ── relations ────────────────────────────────────────────────────────────────


async def test_two_alerts_of_one_device_share_an_incident_with_the_chosen_title(sent):
    rule = await _rule("same_device")
    a = await _host("edge-1", "192.0.2.11")
    b = await _host("edge-2", "192.0.2.12")
    first, second = await _pair(a, a)
    assert first is not None and first == second
    row = await db.get_incident(first)
    assert row["title"] == "Uplink lost" and row["cause"] == "rule" and row["correlation_rule_id"] == rule["id"]
    assert row["alert_count"] == 2 and row["state"] == "open"
    # One notice for the first alert, then one for the incident.
    assert [e.get("event") for e in sent] == [None, "incident"]
    assert sent[1]["incident_title"] == "Uplink lost"
    # The same alert on another device is not paired.
    assert await _incident_of(await _alert(b, "bgp_down")) is None


async def test_alerts_of_linked_devices_share_an_incident_whichever_side_found_the_link(sent):
    await _rule("linked_devices")
    a = await _host("core-1", "192.0.2.21")
    b = await _host("dist-1", "192.0.2.22")
    c = await _host("dist-2", "192.0.2.23")
    far = await _host("far-1", "192.0.2.24")
    peer = await _host("peer-1", "192.0.2.25")
    await _link(a, b)
    await _link(c, a, "cdp")
    await _link(a, peer, "bgp")  # a routing peer may be hops away
    first, second = await _pair(a, b)
    assert first is not None and first == second
    # A third linked device joins the same incident.
    assert await _incident_of(await _alert(c, "bgp_down")) == first
    for other in (far, peer, a):
        assert await _incident_of(await _alert(other, "bgp_down")) is None
    assert (await db.get_incident(first))["alert_count"] == 3


async def test_alerts_of_one_site_share_an_incident(sent):
    await _rule("same_site")
    here, there = await _site("Branch Rule"), await _site("Branch Other")
    a = await _host("br-1", "192.0.2.31", here)
    b = await _host("br-2", "192.0.2.32", here)
    other = await _host("ot-1", "192.0.2.33", there)
    homeless = await _host("no-1", "192.0.2.34")
    first, second = await _pair(a, b)
    assert first is not None and first == second
    row = await db.get_incident(first)
    assert row["title"] == "Uplink lost" and row["site_name"] == "Branch Rule"
    assert await _incident_of(await _alert(other, "bgp_down")) is None
    assert await _incident_of(await _alert(homeless, "bgp_down")) is None


async def test_an_alert_is_named_by_its_type_or_its_alert_rule_too(sent):
    await _rule(alert_a="WAN  Errors", alert_b="Status")
    host = await _host("edge-n", "192.0.2.41")
    alert_rule = await db.create_alert_rule("WAN errors", "if_errors")
    first = await _alert(host, "if_errors", rule_id=alert_rule)
    second = await _alert(host, "tunnel_down", alert_type="status")
    assert await _incident_of(first) is not None
    assert await _incident_of(first) == await _incident_of(second)


# ── window ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("minutes", "together"), [(4.5, True), (6, False)])
async def test_the_two_must_be_raised_within_the_window(sent, minutes, together):
    await _rule(window_minutes=5)
    host = await _host("edge-w", "192.0.2.51")
    first, second = await _pair(host, host, minutes)
    assert (first is not None and first == second) is together
    if not together:
        assert first is None and second is None


async def test_the_order_does_not_matter(sent):
    await _rule()
    host = await _host("edge-o", "192.0.2.52")
    first = await _alert(host, "bgp_down")
    second = await _alert(host, "interface_down")
    assert await _incident_of(first) is not None
    assert await _incident_of(first) == await _incident_of(second)


async def test_an_alert_resolved_meanwhile_counts_but_an_incident_that_is_over_is_not_joined(sent):
    await _rule()
    host = await _host("edge-r", "192.0.2.53")
    first = await _alert(host, "interface_down")
    await db.resolve_alerts_by_operator([first], "alice")
    second = await _alert(host, "bgp_down")
    incident_id = await _incident_of(second)
    assert incident_id is not None and await _incident_of(first) == incident_id
    # Over, though the closing pass has not run yet.
    await db.resolve_alerts_by_operator([second], "alice")
    assert await _incident_of(await _alert(host, "interface_down")) is None


# ── with the built-in grouping ───────────────────────────────────────────────


async def test_without_a_partner_the_site_grouping_stays(sent):
    await _rule()
    site = await _site("Branch Default")
    a = await _host("df-1", "192.0.2.61", site)
    b = await _host("df-2", "192.0.2.62", site)
    first, second = await _pair(a, b)  # not the same device
    assert first is not None and first == second
    row = await db.get_incident(first)
    assert row["title"] == "Alerts at Branch Default" and row["cause"] == "site"
    assert row["correlation_rule_id"] is None


async def test_a_rule_names_the_incident_its_partner_is_in(sent):
    rule = await _rule()
    site = await _site("Branch Named")
    a = await _host("nm-1", "192.0.2.63", site)
    b = await _host("nm-2", "192.0.2.64", site)
    cpu = await _alert(b)
    first, second = await _pair(a, a)
    assert first == second == await _incident_of(cpu) is not None
    row = await db.get_incident(first)
    assert row["title"] == "Uplink lost" and row["correlation_rule_id"] == rule["id"] and row["alert_count"] == 3
    # A later alert of the site still joins, and the title stays.
    assert await _incident_of(await _alert(b, "memory")) == first
    assert (await db.get_incident(first))["title"] == "Uplink lost"


async def test_the_alerts_behind_a_down_device_join_the_incident_a_rule_named(sent):
    await _rule(alert_b="host_down")
    core = await _host("core-d", "192.0.2.65")
    edge = await _host("edge-d", "192.0.2.66")
    first = await _alert(core, "interface_down")
    down = await _alert(core, "host_down", "critical", alert_type="status", root_host_id=core)
    incident_id = await _incident_of(down)
    assert incident_id is not None and await _incident_of(first) == incident_id
    behind = await _alert(edge, "host_unreachable", "info", alert_type="status", notify=False, root_host_id=core)
    assert await _incident_of(behind) == incident_id
    row = await db.get_incident(incident_id)
    assert row["title"] == "Uplink lost" and row["root_host_id"] == core and row["severity"] == "critical"


async def test_a_root_cause_that_joins_a_rules_incident_brings_its_later_alerts(sent):
    await _rule()
    await _rule(alert_a="bgp_down", alert_b="host_down", title="Router lost")
    core = await _host("core-j", "192.0.2.67")
    edge = await _host("edge-j", "192.0.2.68")
    incident_id, _ = await _pair(core, core)
    down = await _alert(core, "host_down", "critical", alert_type="status", root_host_id=core)
    behind = await _alert(edge, "host_unreachable", "info", alert_type="status", notify=False, root_host_id=core)
    assert await _incident_of(down) == incident_id == await _incident_of(behind)
    # The rule that named it first keeps its title.
    assert (await db.get_incident(incident_id))["title"] == "Uplink lost"


async def test_the_oldest_rule_with_a_partner_decides(sent):
    await _rule(alert_a="fan", title="No partner")
    await _rule(title="First")
    await _rule(title="Second")
    host = await _host("edge-f", "192.0.2.69")
    incident_id, _ = await _pair(host, host)
    assert (await db.get_incident(incident_id))["title"] == "First"


# ── change ───────────────────────────────────────────────────────────────────


async def test_off_changed_or_deleted_leaves_the_incidents_already_made(sent):
    rule = await _rule()
    a = await _host("ch-1", "192.0.2.71")
    b = await _host("ch-2", "192.0.2.72")
    c = await _host("ch-3", "192.0.2.73")
    made, _ = await _pair(a, a)
    assert (await db.set_correlation_rule_enabled(rule["id"], False))["enabled"] == 0
    assert await _pair(b, b) == (None, None)
    changed = await db.update_correlation_rule(rule["id"], **engine.clean_rule(_fields(title="Renamed")))
    assert changed["title"] == "Renamed" and changed["enabled"] == 0
    assert (await db.delete_correlation_rule(rule["id"]))["id"] == rule["id"]
    assert await db.delete_correlation_rule(rule["id"]) is None
    assert await _pair(c, c) == (None, None)
    row = await db.get_incident(made)
    assert row["title"] == "Uplink lost" and row["alert_count"] == 2 and row["state"] == "open"


async def test_incidents_off_turns_rules_off(sent, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "incidents_enabled", False)
    await _rule()
    host = await _host("edge-off", "192.0.2.74")
    assert await _pair(host, host) == (None, None)


# ── replay ───────────────────────────────────────────────────────────────────


def _past(
    ident: int, metric: str, clock: str, host: int = 1, site: int | None = None, ended: str | None = None
) -> dict:
    return {
        "id": ident,
        "host_id": host,
        "hostname": f"host-{host}",
        "site_id": site,
        "metric": metric,
        "alert_type": "threshold",
        "rule_name": "",
        "severity": "critical" if metric == "bgp_down" else "warning",
        "created_at": f"2026-03-01 {clock}:00",
        "ended_at": f"2026-03-01 {ended}:00" if ended else None,
    }


def _replayed(rule: dict, alerts: list[dict], neighbors: dict | None = None) -> list[list[int]]:
    found = engine.replay(engine.clean_rule(rule), alerts, neighbors or {})
    return [[row["id"] for row in group["alerts"]] for group in found["groups"]]


def test_replay_follows_each_relation():
    alerts = [
        _past(1, "interface_down", "10:00", host=1, site=7),
        _past(2, "bgp_down", "10:01", host=1, site=7),
        _past(3, "bgp_down", "10:02", host=2, site=8),
        _past(4, "bgp_down", "10:03", host=3, site=7),
        _past(5, "bgp_down", "10:03", host=4),
    ]
    neighbors = {1: {2}, 2: {1}}
    assert _replayed(_fields("same_device"), alerts, neighbors) == [[1, 2]]
    assert _replayed(_fields("linked_devices"), alerts, neighbors) == [[1, 3]]
    assert _replayed(_fields("same_site"), alerts, neighbors) == [[1, 2, 4]]


def test_replay_keeps_to_the_window_and_to_incidents_still_open():
    alerts = [
        _past(1, "interface_down", "10:00", ended="10:03"),
        _past(2, "bgp_down", "10:05", ended="10:06"),  # exactly the window
        _past(3, "interface_down", "10:07"),  # the incident is over
        _past(4, "bgp_down", "10:20"),  # past the window
        _past(5, "interface_down", "10:24"),
        _past(6, "bgp_down", "10:28"),
    ]
    assert _replayed(_fields(), alerts) == [[4, 5, 6], [1, 2]]
    found = engine.replay(engine.clean_rule(_fields()), reversed(alerts), {})
    assert (found["alerts_a"], found["alerts_b"], found["alert_count"]) == (3, 3, 5)
    newest = found["groups"][0]
    assert newest["severity"] == "critical" and newest["hosts"] == 1
    assert newest["opened_at"] == "2026-03-01 10:24:00"


# ── api ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def _call(client, method: str, url: str, body: dict | None = None):
    return getattr(client, method)(url, **({} if body is None else {"json": body}))


def _ok(client, method: str, url: str, body: dict | None = None, status: int = 200) -> dict:
    resp = _call(client, method, url, body)
    assert resp.status_code == status, resp.text
    return resp.json()


def _run(admin, coro_fn):
    """Run a database coroutine on the app's event loop."""
    return admin.raw.portal.call(coro_fn)


async def _rule_audit() -> list[str]:
    rows = await db.get_audit_events(limit=200)
    return sorted(r["action"] for r in rows if r["action"].startswith("correlation_rule."))


def test_api_keeps_rules(admin):
    assert _ok(admin, "get", RULES) == {"rules": []}
    rule = _ok(admin, "post", RULES, _fields(), 201)["rule"]
    assert rule["enabled"] is True and rule["title"] == "Uplink lost" and rule["window_minutes"] == 5
    url = f"{RULES}/{rule['id']}"
    assert _ok(admin, "post", f"{url}/enabled", {"enabled": False})["rule"]["enabled"] is False
    # Changing a rule that is off leaves it off.
    changed = _ok(admin, "put", url, _fields("same_site", title="Site lost"))["rule"]
    assert (changed["title"], changed["relation"], changed["enabled"]) == ("Site lost", "same_site", False)
    assert _ok(admin, "get", RULES)["rules"] == [changed]
    assert _ok(admin, "delete", url) == {"ok": True}
    for method, path, body in (
        ("put", url, _fields()),
        ("post", f"{url}/enabled", {"enabled": True}),
        ("delete", url, None),
        ("delete", f"{RULES}/{2**40}", None),
    ):
        assert _call(admin, method, path, body).status_code == 404
    assert _run(admin, _rule_audit) == [
        "correlation_rule.created",
        "correlation_rule.deleted",
        "correlation_rule.disabled",
        "correlation_rule.updated",
    ]


def test_api_refuses_a_bad_rule(admin):
    assert _call(admin, "post", RULES, _fields(title=" ")).status_code == 400
    for bad in ({"relation": "same_rack"}, {"window_minutes": 0}, {"window": 5}):
        assert _call(admin, "post", RULES, _fields(**bad)).status_code == 422
    assert _ok(admin, "get", RULES) == {"rules": []}


def test_api_test_replays_the_last_7_days_and_changes_nothing(admin):
    async def seed() -> tuple[list[int], int]:
        a = await _host("rp-1", "198.51.100.21")
        b = await _host("rp-2", "198.51.100.22")
        await _link(b, a)
        ids = []
        for host, metric, minutes in (
            (a, "interface_down", 8 * 1440),  # before the 7 days
            (b, "bgp_down", 8 * 1440 - 1),
            (a, "interface_down", 3000),
            (b, "bgp_down", 2997),
            (b, "bgp_down", 60),  # alone
            (a, "cpu", 2998),
        ):
            ident = await _alert(host, metric)
            await _raised_ago(ident, minutes)
            await db.resolve_alerts_by_operator([ident], "alice")
            ids.append(ident)
        return ids, a

    ids, host = _run(admin, seed)
    before = _ok(admin, "get", "/api/monitoring/incidents")["all"]
    found = _ok(admin, "post", f"{RULES}/test", _fields("linked_devices"))
    assert found["days"] == 7 and found["truncated"] is False
    assert (found["alerts_a"], found["alerts_b"], found["alert_count"], found["group_count"]) == (1, 2, 2, 1)
    [group] = found["groups"]
    assert group["title"] == "Uplink lost" and group["alert_count"] == 2 and group["hosts"] == 2
    assert [row["id"] for row in group["alerts"]] == ids[2:4]
    assert group["alerts"][0]["host_id"] == host and group["alerts"][0]["hostname"] == "rp-1"
    assert _ok(admin, "post", f"{RULES}/test", _fields("same_device"))["groups"] == []
    # Nothing saved, grouped or audited.
    assert _ok(admin, "get", RULES) == {"rules": []} and _run(admin, _rule_audit) == []
    assert _ok(admin, "get", "/api/monitoring/incidents")["all"] == before


def test_api_needs_modify_and_a_scoped_caller_only_reads(admin):
    group = _run(admin, _own_group)
    rule = _ok(admin, "post", RULES, _fields(), 201)["rule"]
    url = f"{RULES}/{rule['id']}"
    writes = [
        ("post", RULES, _fields()),
        ("post", f"{RULES}/test", _fields()),
        ("put", url, _fields(title="Other")),
        ("post", f"{url}/enabled", {"enabled": False}),
        ("delete", url, None),
    ]
    reader = user_client(admin, "cr-reader", features=["monitoring"])
    scoped = user_client(admin, "cr-scoped", features=["monitoring", "monitoring.write"], read_groups=[group])
    nobody = user_client(admin, "cr-nobody", features=["inventory"])
    for client in (reader, scoped, nobody):
        for method, path, body in writes:
            assert _call(client, method, path, body).status_code == 403, (method, path)
    assert _ok(reader, "get", RULES)["rules"] == _ok(scoped, "get", RULES)["rules"] == [rule]
    assert _call(nobody, "get", RULES).status_code == 403
    writer = user_client(admin, "cr-writer", features=["monitoring", "monitoring.write"])
    assert _ok(writer, "put", url, _fields(title="Other"))["rule"]["title"] == "Other"


async def _own_group() -> int:
    return int(await db.create_group("cr-mine"))
