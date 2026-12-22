"""Host health reasons (``netcontrol.host_health``):
``GET /api/monitoring/hosts/{host_id}/health``, the ``health`` summary of
``GET /api/monitoring/polls`` and the Dashboard's ``device_health``, and the
``reason`` of each alert of ``GET /api/monitoring/alerts``."""

from __future__ import annotations

import functools
import json
from datetime import UTC, datetime, timedelta

import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import app as app_module, host_health as hh, interface_rules
from netcontrol.integrations.apc import snmp as apc_snmp
from netcontrol.routes import monitoring
from netcontrol.routes.monitoring import _track_availability_from_poll

import pg_raw
from mcp_helpers import admin_client, user_client
from query_counter import statements_counted

POLLS = "/api/monitoring/polls"


def _health_url(host_id: int) -> str:
    return f"/api/monitoring/hosts/{host_id}/health"


# ── Pure helpers ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("alert", "kind", "subject"),
    [
        ({"metric": "host_down", "dedup_key": "4:host_down:status"}, "host_down", None),
        ({"metric": "host_unreachable", "dedup_key": "4:host_unreachable:status"}, "host_unreachable", None),
        (
            {
                "metric": interface_rules.CRITICAL_DOWN_METRIC,
                "dedup_key": interface_rules.critical_down_key(4, "Gi0/2"),
            },
            "interface_down",
            ("interface", None, "Gi0/2"),
        ),
        (
            {"metric": "if_down", "dedup_key": interface_rules.interface_alert_key(4, "if_down", 3, "Gi0/7")},
            "alert",
            ("interface", None, "Gi0/7"),
        ),
        (
            {"metric": apc_snmp.ALERT_ON_BATTERY, "dedup_key": apc_snmp.alert_dedup_key(4, apc_snmp.ALERT_ON_BATTERY)},
            "vendor",
            ("vendor", None, apc_snmp.ALERT_ON_BATTERY),
        ),
        (
            {"metric": "sla_uptime", "alert_type": "sla_breach", "dedup_key": "sla:9:4"},
            "sla_missed",
            ("sla_target", 9, ""),
        ),
        (
            {"metric": "cert_expiry", "alert_type": "certificate", "dedup_key": "tlscert:5:expiry:expiring"},
            "certificate",
            ("certificate", 5, ""),
        ),
        (
            {"metric": "cert_weak", "alert_type": "certificate", "dedup_key": "tlscert:5:weak"},
            "alert",
            ("certificate", 5, ""),
        ),
        (
            {"metric": "probe_down", "alert_type": "synthetic_probe", "dedup_key": "probe:6:down"},
            "probe",
            ("probe", 6, ""),
        ),
        ({"metric": "cpu", "alert_type": "threshold", "dedup_key": "4:cpu:threshold"}, "alert", None),
    ],
)
def test_alert_subject_names_the_kind_and_the_thing_behind(alert, kind, subject):
    found_kind, found_subject = hh.alert_subject(alert)
    assert found_kind == kind
    if subject is None:
        assert found_subject is None
    else:
        assert (found_subject["type"], found_subject["id"], found_subject["name"]) == subject


def test_alert_reason_carries_the_facts_of_its_line():
    reason = hh.alert_reason(
        {
            "id": 12,
            "metric": "cpu",
            "alert_type": "threshold",
            "severity": "warning",
            "value": "95.5",
            "threshold": 90,
            "rule_id": 3,
            "rule_name": "High CPU",
            "created_at": "2026-03-04 05:06:07",
            "message": "CPU 95.5%",
            "acknowledged": 0,
            "dedup_key": "4:cpu:threshold",
        }
    )
    assert set(hh.reason_fields()) <= set(reason)
    assert reason["kind"] == "alert" and reason["alert_id"] == 12
    assert (reason["value"], reason["threshold"]) == (95.5, 90.0)
    assert (reason["rule_id"], reason["rule_name"]) == (3, "High CPU")
    assert reason["since"] == "2026-03-04 05:06:07" and reason["acknowledged"] is False


def test_state_is_reachability_first_then_the_worst_reason():
    assert hh.state_of("down", [{"severity": "info"}]) == "down"
    assert hh.state_of("unreachable", []) == "unreachable"
    assert hh.state_of("up", [{"severity": "warning"}, {"severity": "critical"}]) == "critical"
    assert hh.state_of("up", [{"severity": "warning"}]) == "warning"
    assert hh.state_of("up", [{"severity": "info"}]) == "ok"
    assert hh.state_of("up", []) == "ok"


# ── The endpoints ────────────────────────────────────────────────────────────


async def _never(_loop_fn) -> None:
    """Stands in for ``_start_jittered``: the background loops never start, so
    their statements are not counted with a route's."""
    return None


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setattr(app_module, "_start_jittered", _never)
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    monkeypatch.setitem(state.MONITORING_CONFIG, "critical_links_auto", False)
    monitoring.clear_critical_interface_cache()
    request.addfinalizer(monitoring.clear_critical_interface_cache)
    return admin_client(monkeypatch, request)


async def _poll(host_id: int, status: str, if_details: list[dict] | None = None) -> None:
    details = json.dumps(if_details or [])
    poll_id = await db.create_monitoring_poll(host_id, poll_status=status, if_details=details)
    await _track_availability_from_poll({"host_id": host_id, "poll_status": status, "if_details": []}, poll_id)


async def _world() -> dict[str, int]:
    """Group A: core-01 with one reason of every kind but reachability,
    dist-01 down, acc-01 unreachable behind it. Group B: other-01 (a member,
    with core-01, of a service that is down) and clean-01 (nothing open)."""
    group_a = await db.create_group("health-a")
    group_b = await db.create_group("health-b")
    ids = {
        "a": group_a,
        "b": group_b,
        "core": await db.add_host(group_a, "core-01", "192.0.2.1", address_confirmed=True),
        "dist": await db.add_host(group_a, "dist-01", "192.0.2.2", address_confirmed=True),
        "acc": await db.add_host(group_a, "acc-01", "192.0.2.3", address_confirmed=True),
        "other": await db.add_host(group_b, "other-01", "192.0.2.4", address_confirmed=True),
        "clean": await db.add_host(group_b, "clean-01", "192.0.2.5", address_confirmed=True),
    }
    await db.upsert_topology_link(ids["core"], "192.0.2.1", "Gi0/2", ids["dist"], "192.0.2.2", "dist-01", "Gi0/1")
    await db.upsert_topology_link(ids["dist"], "192.0.2.2", "Gi0/3", ids["acc"], "192.0.2.3", "acc-01", "Gi0/1")
    for name in ("core", "dist", "acc", "other", "clean"):
        await _poll(ids[name], "ok")
    await _poll(ids["core"], "ok", [{"name": "GigabitEthernet0/2", "status": "down"}])
    for _ in range(2):
        await _poll(ids["dist"], "error")
        await _poll(ids["acc"], "error")
    await monitoring._evaluate_host_reachability()
    await db.replace_critical_interfaces(ids["core"], ["Gi0/2"])

    core = ids["core"]
    rule = await db.create_alert_rule("High CPU", "cpu", value=90, severity="warning")
    ids["cpu_alert"] = await db.create_monitoring_alert(
        core,
        None,
        "threshold",
        "cpu",
        "CPU 95%",
        "warning",
        value=95,
        threshold=90,
        rule_id=rule,
        dedup_key=f"{core}:cpu:threshold",
    )
    ids["rule"] = rule
    ids["if_alert"] = await db.create_monitoring_alert(
        core,
        None,
        "status",
        interface_rules.CRITICAL_DOWN_METRIC,
        "Critical interface Gi0/2 is down",
        "critical",
        dedup_key=interface_rules.critical_down_key(core, "Gi0/2"),
    )
    held = await db.create_monitoring_alert(
        core,
        None,
        "threshold",
        "memory",
        "Memory 91%",
        "warning",
        dedup_key=f"{core}:memory:threshold",
        hold_acknowledged=True,
    )
    await db.acknowledge_monitoring_alert(held, "operator")

    target = await db.create_sla_target("Core uptime", "uptime", 99.9, 99.0, host_id=core)
    ids["sla_target"] = target
    await pg_raw.execute(
        """INSERT INTO sla_target_status (target_id, host_id, metric, value, target_value, warning_value,
                                          status, window_days, status_since)
           VALUES ($1, $2, 'uptime', 98.5, 99.9, 99.0, 'breach', 30, '2026-03-01 00:00:00')""",
        target,
        core,
    )
    not_after = datetime.now(UTC) + timedelta(days=20)
    ids["cert"] = await pg_raw.fetchval(
        """INSERT INTO tls_certificates (source, host_id, port, common_name, status, not_after)
           VALUES ('scan', $1, 443, 'core-01.example.com', 'ok', $2) RETURNING id""",
        core,
        not_after,
    )
    ids["probe"] = await pg_raw.fetchval(
        """INSERT INTO synthetic_probes (name, probe_type, target, host_id, status, status_since, alert_down,
                                         last_detail)
           VALUES ('core web', 'http', 'https://core-01.example.com/', $1, 'down', now(), 1, 'HTTP 503')
           RETURNING id""",
        core,
    )
    ids["probe_alert"] = await db.create_monitoring_alert(
        core,
        None,
        "synthetic_probe",
        "probe_down",
        "Probe core web is down",
        "critical",
        dedup_key=f"probe:{ids['probe']}:down",
    )
    ids["service"] = await pg_raw.fetchval(
        "INSERT INTO services (name, status, status_since) VALUES ('Branch access', 'down', now()) RETURNING id"
    )
    for host in (core, ids["other"]):
        await pg_raw.execute(
            "INSERT INTO service_members (service_id, member_type, host_id, state) VALUES ($1, 'host', $2, 'down')",
            ids["service"],
            host,
        )
    await db.set_host_vendor_status(core, apc_snmp.STATUS_KIND, {"output_status": 3, "battery_status": 2})

    future = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    await db.create_alert_suppression("core cpu", future, host_id=core, metric="cpu")
    start = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    end = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    await db.create_maintenance_window("Site A upgrade", start, end, group_ids=[group_a])
    return ids


def _ok(resp) -> dict:
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_host_health_lists_every_reason_kind_worst_first(admin):
    ids = admin.raw.portal.call(_world)
    body = _ok(admin.get(_health_url(ids["core"])))
    assert body["host_id"] == ids["core"]
    assert body["ip_address"] == "192.0.2.1"
    assert body["state"] == "critical" and body["reachability"] == "up"
    reasons = body["reasons"]
    kinds = [r["kind"] for r in reasons]
    assert set(kinds) == {"vendor", "interface_down", "alert", "sla_missed", "certificate", "probe", "service"}
    # Critical before warning; at one severity, by kind.
    ranks = [hh.SEVERITY_RANK[r["severity"]] for r in reasons]
    assert ranks == sorted(ranks)
    assert kinds[0] == "interface_down"

    by_kind: dict[str, list[dict]] = {}
    for reason in reasons:
        by_kind.setdefault(reason["kind"], []).append(reason)
        assert set(hh.reason_fields()) <= set(reason)

    # Each open alert is listed once, merged into the reason of its thing.
    (interface,) = by_kind["interface_down"]
    assert interface["subject"]["name"] == "GigabitEthernet0/2" and interface["alert_id"] == ids["if_alert"]
    (probe,) = by_kind["probe"]
    assert probe["subject"] == {"type": "probe", "id": ids["probe"], "name": "core web"}
    assert probe["alert_id"] == ids["probe_alert"] and "HTTP 503" in probe["message"]

    alerts = {r["metric"]: r for r in by_kind["alert"]}
    assert set(alerts) == {"cpu", "memory"}
    cpu = alerts["cpu"]
    assert (cpu["alert_id"], cpu["value"], cpu["threshold"]) == (ids["cpu_alert"], 95.0, 90.0)
    assert (cpu["rule_id"], cpu["rule_name"]) == (ids["rule"], "High CPU") and cpu["since"]
    assert alerts["memory"]["acknowledged"] is True

    (sla,) = by_kind["sla_missed"]
    assert sla["subject"] == {"type": "sla_target", "id": ids["sla_target"], "name": "Core uptime"}
    assert (sla["severity"], sla["value"], sla["threshold"], sla["status"]) == ("critical", 98.5, 99.0, "breach")
    (cert,) = by_kind["certificate"]
    assert cert["subject"]["id"] == ids["cert"] and cert["tier"] == "expiring" and cert["severity"] == "warning"
    assert cert["days_left"] in (19, 20) and cert["threshold"] == 30.0
    (service,) = by_kind["service"]
    assert service["subject"] == {"type": "service", "id": ids["service"], "name": "Branch access"}
    assert service["severity"] == "critical" and service["members"][0]["member_type"] == "host"
    (vendor,) = by_kind["vendor"]
    assert vendor["metric"] == apc_snmp.ALERT_ON_BATTERY and vendor["vendor"] == apc_snmp.STATUS_KIND

    assert (body["alerts_open"], body["alerts_open_worst"]) == (3, "critical")
    assert (body["alerts_acked"], body["alerts_acked_worst"]) == (1, "warning")
    assert body["suppressed"] is False and body["suppressed_metrics"] == ["cpu"]
    assert body["maintenance"] == ["Site A upgrade"]


def test_down_and_unreachable_hosts_lead_with_reachability(admin):
    ids = admin.raw.portal.call(_world)
    dist = _ok(admin.get(_health_url(ids["dist"])))
    assert dist["state"] == "down"
    top = dist["reasons"][0]
    assert top["kind"] == "host_down" and top["since"] and top["alert_id"] is not None
    acc = _ok(admin.get(_health_url(ids["acc"])))
    assert acc["state"] == "unreachable"
    assert acc["reasons"][0]["kind"] == "host_unreachable" and acc["reasons"][0]["behind"] == ["dist-01"]


def test_clean_host_has_nothing_open(admin):
    ids = admin.raw.portal.call(_world)
    body = _ok(admin.get(_health_url(ids["clean"])))
    assert body["state"] == "ok" and body["reasons"] == []
    assert body["alerts_open"] == 0 and body["suppressed"] is False and body["maintenance"] == []
    assert admin.get(_health_url(999999)).status_code == 404


def test_scoped_user_sees_no_reason_of_a_host_outside_their_groups(admin):
    ids = admin.raw.portal.call(_world)
    # The admin sees the down service on other-01 (it has a member in group A).
    other = _ok(admin.get(_health_url(ids["other"])))
    assert [r["kind"] for r in other["reasons"]] == ["service"]

    viewer = user_client(admin, "health-b-viewer", features=["monitoring"], read_groups=[ids["b"]])
    assert viewer.get(_health_url(ids["core"])).status_code == 404
    mine = _ok(viewer.get(_health_url(ids["other"])))
    # The service also covers core-01 (group A): not theirs to read.
    assert mine["reasons"] == [] and mine["state"] == "ok"

    rows = _ok(viewer.get(POLLS))
    assert {r["host_id"] for r in rows} == {ids["other"], ids["clean"]}
    assert all(r["health"]["top_reason"] is None for r in rows)

    alerts = _ok(viewer.get("/api/monitoring/alerts"))
    assert alerts == []


def test_list_routes_carry_state_top_reason_and_alert_count(admin):
    ids = admin.raw.portal.call(_world)
    rows = {r["host_id"]: r["health"] for r in _ok(admin.get(POLLS))}
    assert rows[ids["core"]]["state"] == "critical"
    assert rows[ids["core"]]["top_reason"]["kind"] == "interface_down"
    assert (rows[ids["core"]]["alerts_open"], rows[ids["core"]]["alerts_acked"]) == (3, 1)
    assert rows[ids["core"]]["reason_count"] == 8 and rows[ids["core"]]["maintenance"] is True
    assert rows[ids["dist"]]["state"] == "down" and rows[ids["dist"]]["top_reason"]["kind"] == "host_down"
    assert rows[ids["acc"]]["state"] == "unreachable"
    assert rows[ids["clean"]] == {
        "state": "ok",
        "top_reason": None,
        "reason_count": 0,
        "alerts_open": 0,
        "alerts_acked": 0,
        "suppressed": False,
        "maintenance": False,
    }

    dashboard = _ok(admin.get("/api/dashboard"))
    health = {r["host_id"]: r["health"] for r in dashboard["device_health"]}
    assert health[ids["core"]]["top_reason"]["kind"] == "interface_down"
    assert health[ids["dist"]]["state"] == "down"


def test_alert_list_carries_each_alerts_reason(admin):
    ids = admin.raw.portal.call(_world)
    alerts = {a["id"]: a for a in _ok(admin.get("/api/monitoring/alerts"))}
    cpu = alerts[ids["cpu_alert"]]
    assert cpu["rule_name"] == "High CPU"
    reason = cpu["reason"]
    assert (reason["kind"], reason["value"], reason["threshold"], reason["rule_name"]) == (
        "alert",
        95.0,
        90.0,
        "High CPU",
    )
    assert alerts[ids["probe_alert"]]["reason"]["subject"] == {"type": "probe", "id": ids["probe"], "name": ""}
    assert alerts[ids["if_alert"]]["reason"]["kind"] == "interface_down"


def test_alert_routes_and_health_reasons_say_what_to_check(admin):
    """MC-17: the alert detail carries its ``guidance``, each alert of the
    list its ``guidance_key`` (an entry of ``GET
    /api/monitoring/alert-guidance``), each health reason its ``guidance``."""
    ids = admin.raw.portal.call(_world)
    catalog = _ok(admin.get("/api/monitoring/alert-guidance"))["entries"]
    alerts = {a["id"]: a for a in _ok(admin.get("/api/monitoring/alerts"))}
    assert alerts[ids["cpu_alert"]]["guidance_key"] == "metric:cpu"
    assert alerts[ids["probe_alert"]]["guidance_key"] == "type:synthetic_probe"
    assert all(a["guidance_key"] in catalog for a in alerts.values())

    detail = _ok(admin.get(f"/api/monitoring/alerts/{ids['cpu_alert']}"))
    assert detail["guidance"] == catalog["metric:cpu"]
    assert detail["guidance"]["tab"] == "overview" and detail["guidance"]["checks"]

    reasons = _ok(admin.get(_health_url(ids["core"])))["reasons"]
    by_kind = {r["kind"]: r["guidance"]["key"] for r in reasons}
    assert by_kind["service"] == "kind:service"
    assert by_kind["sla_missed"] == "type:sla_breach"
    assert by_kind["interface_down"] == "metric:interface_critical_down"
    assert all(r["guidance"]["title"] for r in reasons)
    dist = _ok(admin.get(_health_url(ids["dist"])))
    assert dist["reasons"][0]["guidance"]["key"] == "metric:host_down"
    # The list rows' summaries stay lean.
    for row in _ok(admin.get(POLLS)):
        top = (row.get("health") or {}).get("top_reason")
        assert top is None or "guidance" not in top


def test_alert_detail_names_the_interface_of_a_per_interface_alert(admin):
    """MP-07: the alert detail names the interface a per-interface alert is
    about (``interface``), so the page links its top talkers; None for an
    alert about no interface."""
    ids = admin.raw.portal.call(_world)
    assert _ok(admin.get(f"/api/monitoring/alerts/{ids['if_alert']}"))["interface"] == "Gi0/2"
    assert _ok(admin.get(f"/api/monitoring/alerts/{ids['cpu_alert']}"))["interface"] is None


def test_alert_detail_gives_the_index_of_the_interface_from_its_last_poll(admin):
    """The Compare metrics link needs the SNMP index: given when the host's
    last poll lists the interface, None for an unlisted one or another alert."""
    ids = admin.raw.portal.call(_world)
    url = f"/api/monitoring/alerts/{ids['if_alert']}"
    assert _ok(admin.get(url))["interface_index"] is None

    async def _poll_lists_interfaces():
        await db.upsert_interface_stats_batch(
            [(ids["core"], 0, "Gi0/1", 1000, 1, 1), (ids["core"], 7, "Gi0/2", 1000, 1, 1)]
        )

    admin.raw.portal.call(_poll_lists_interfaces)
    assert _ok(admin.get(url))["interface"] == "Gi0/2"
    assert _ok(admin.get(url))["interface_index"] == 7
    assert _ok(admin.get(f"/api/monitoring/alerts/{ids['cpu_alert']}"))["interface_index"] is None


def test_problems_only_lists_the_flagged_hosts_and_counts_them(admin):
    ids = admin.raw.portal.call(_world)
    page = _ok(admin.get(POLLS, params={"problems": "true", "with_total": "true"}))
    flagged = {r["host_id"] for r in page["polls"]}
    # other-01 is a member of a down service: it is flagged too.
    assert flagged == {ids["core"], ids["dist"], ids["acc"], ids["other"]}
    assert page["total"] == 4
    assert page["polls"] == [r for r in _ok(admin.get(POLLS)) if r["health"]["state"] != "ok"]
    second = _ok(admin.get(POLLS, params={"problems": "true", "with_total": "true", "limit": 2, "offset": 2}))
    assert second == {"polls": page["polls"][2:], "total": 4}
    searched = _ok(admin.get(POLLS, params={"problems": "true", "with_total": "true", "q": "core"}))
    assert [r["host_id"] for r in searched["polls"]] == [ids["core"]]

    viewer = user_client(admin, "health-b-problems", features=["monitoring"], read_groups=[ids["b"]])
    mine = _ok(viewer.get(POLLS, params={"problems": "true", "with_total": "true"}))
    # The service's down member in group A is not theirs to read: nothing flagged.
    assert mine == {"polls": [], "total": 0}


def test_problems_page_reads_poll_columns_only_for_visible_matches(admin, monkeypatch):
    ids = admin.raw.portal.call(_world)
    viewer = user_client(admin, "health-a-problems", features=["monitoring"], read_groups=[ids["a"]])
    params = {"problems": True, "with_total": True, "limit": 1, "offset": 1, "include_details": True}
    expected = _ok(viewer.get(POLLS))
    assert [row["host_id"] for row in expected] == [ids["acc"], ids["core"], ids["dist"]]
    reads = []
    original = db.get_latest_monitoring_polls

    async def measured(*args, **kwargs):
        rows = await original(*args, **kwargs)
        reads.append([(row["host_id"], set(row)) for row in rows])
        return rows

    monkeypatch.setattr(db, "get_latest_monitoring_polls", measured)
    assert _ok(viewer.get(POLLS, params=params)) == {"polls": expected[1:2], "total": 3}
    keys, page = reads
    assert keys == [(row["host_id"], {"host_id", "group_id"}) for row in expected]
    assert [host for host, _ in page] == [ids["core"]]
    assert _ok(viewer.get(POLLS, params={**params, "offset": 3})) == {"polls": [], "total": 3}
    assert _ok(viewer.get(POLLS, params={**params, "group_id": ids["b"]})) == {"polls": [], "total": 0}


def test_problems_uses_live_reasons_even_without_polls_or_alerts(admin, monkeypatch):
    ids = admin.raw.portal.call(_world)
    call = admin.raw.portal.call
    host = call(db.add_host, ids["b"], "new-01", "192.0.2.6")
    call(db.set_host_vendor_status, host, apc_snmp.STATUS_KIND, {"output_status": 3, "battery_status": 2})
    call(db.create_monitoring_alert, ids["clean"], None, "threshold", "cpu", "CPU reading", "info")
    quiet = call(db.add_host, ids["b"], "quiet-01", "192.0.2.7")
    built = []
    empty_health = hh._empty_health

    def record_health(host_id):
        built.append(host_id)
        return empty_health(host_id)

    monkeypatch.setattr(hh, "_empty_health", record_health)
    params = {"group_id": ids["b"], "problems": True}
    assert [r["host_id"] for r in _ok(admin.get(POLLS, params=params))] == [ids["other"]]
    params.update(all_hosts=True, monitored_by="poll")
    rows = _ok(admin.get(POLLS, params=params))
    assert [r["host_id"] for r in rows] == [host, ids["other"]]
    assert rows[0]["health"]["top_reason"]["kind"] == "vendor" and rows[0]["id"] is None
    assert host in built and quiet not in built
    assert _ok(admin.get(POLLS, params={**params, "down": "if_down"})) == []
    call(db.set_host_vendor_status, host, apc_snmp.STATUS_KIND, {"output_status": 2, "battery_status": 2})
    assert [r["host_id"] for r in _ok(admin.get(POLLS, params=params))] == [ids["other"]]


def test_down_filter_keeps_the_hosts_with_a_down_interface(admin):
    ids = admin.raw.portal.call(_world)
    admin.raw.portal.call(
        functools.partial(db.create_monitoring_poll, poll_status="ok", if_down_count=2, vpn_tunnels_down=1),
        ids["clean"],
    )
    for all_hosts in ("false", "true"):
        params = {"down": "if_down", "with_total": "true", "all_hosts": all_hosts}
        page = _ok(admin.get(POLLS, params=params))
        assert [r["host_id"] for r in page["polls"]] == [ids["clean"]] and page["total"] == 1
    vpn = _ok(admin.get(POLLS, params={"down": "vpn_down", "with_total": "true", "all_hosts": "true"}))
    assert vpn["total"] == 1
    assert admin.get(POLLS, params={"down": "cpu"}).status_code == 422


async def _more_hosts(group_id: int, start: int, count: int) -> None:
    for n in range(start, start + count):
        host = await db.add_host(group_id, f"extra-{n:02d}", f"198.51.100.{n}", address_confirmed=True)
        await _poll(host, "ok")
        await db.create_monitoring_alert(
            host, None, "threshold", "cpu", "CPU 93%", "warning", dedup_key=f"{host}:cpu:t"
        )


def _measured(admin, monkeypatch, url: str) -> list[str]:
    """The statements of one call, after a warm-up call: the session and
    the process-wide caches (the critical interface sets, the schema
    reads after a cache reset) are read once, not counted.

    Measured twice, the shorter list kept: the counter also records the
    statements of work the app does on the side (the loops that run at start,
    which ``_never`` does not stop), which can only add to a call."""
    app_module._dashboard_cache.clear()
    _ok(admin.get(url))
    runs: list[list[str]] = []
    for _ in range(2):
        app_module._dashboard_cache.clear()
        with statements_counted(monkeypatch) as seen:
            _ok(admin.get(url))
        runs.append(seen)
    return min(runs, key=len)


def test_list_routes_read_a_fixed_number_of_statements(admin, monkeypatch):
    ids = admin.raw.portal.call(_world)
    admin.raw.portal.call(_more_hosts, ids["b"], 10, 2)
    few = _measured(admin, monkeypatch, POLLS)
    problems_few = _measured(admin, monkeypatch, POLLS + "?problems=true&limit=1")
    dash_few = _measured(admin, monkeypatch, "/api/dashboard")
    admin.raw.portal.call(_more_hosts, ids["b"], 20, 12)
    many = _measured(admin, monkeypatch, POLLS)
    problems_many = _measured(admin, monkeypatch, POLLS + "?problems=true&limit=1")
    dash_many = _measured(admin, monkeypatch, "/api/dashboard")
    assert len(_ok(admin.get(POLLS))) == 5 + 2 + 12
    assert len(many) == len(few)
    assert len(problems_many) == len(problems_few) == len(few) + 1
    assert len(dash_many) == len(dash_few)


def test_health_history_route_blanks_an_unreadable_service_and_hides_an_unreadable_host(admin):
    ids = admin.raw.portal.call(_world)
    reason = {
        "kind": "service",
        "severity": "critical",
        "message": "Service Branch access is down",
        "subject": {"type": "service", "id": ids["service"], "name": "Branch access"},
    }

    async def store():
        await pg_raw.execute(
            "INSERT INTO host_health_transitions (host_id, old_state, new_state, top_reason, transition_at)"
            " VALUES ($1, 'ok', 'critical', $2, now() - interval '2 hours')",
            ids["other"],
            json.dumps(reason),
        )

    admin.raw.portal.call(store)
    url = f"/api/monitoring/hosts/{ids['other']}/health-history"
    line = _ok(admin.get(url, params={"hours": 24}))
    assert [c["new_state"] for c in line["changes"]] == ["critical"]
    assert line["changes"][0]["reason"]["message"] == "Service Branch access is down"

    viewer = user_client(admin, "health-b-history", features=["monitoring"], read_groups=[ids["b"]])
    seen = _ok(viewer.get(url, params={"hours": 24}))["changes"][0]["reason"]
    assert seen["subject"] is None and "Branch access" not in json.dumps(seen)
    assert viewer.get(f"/api/monitoring/hosts/{ids['core']}/health-history").status_code == 404
    assert admin.get("/api/monitoring/hosts/999999/health-history").status_code == 404
    assert admin.get(url, params={"hours": 0}).status_code == 422


def test_health_rollup_route_counts_only_the_hosts_of_the_callers_groups_and_sites(admin, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    ids = admin.raw.portal.call(_world)

    async def store():
        north = (await db.create_geo_site(name="Route North"))["id"]
        south = (await db.create_geo_site(name="Route South"))["id"]
        for host, site, new_state in ((ids["core"], north, "ok"), (ids["other"], south, "critical")):
            await pg_raw.execute("UPDATE hosts SET site_id = $1 WHERE id = $2", site, host)
            await pg_raw.execute(
                "INSERT INTO host_health_transitions (host_id, old_state, new_state, transition_at)"
                " VALUES ($1, 'unknown', $2, now() - interval '3 hours')",
                host,
                new_state,
            )

    admin.raw.portal.call(store)
    url = "/api/monitoring/health-rollup"
    sites = {b["name"]: b for b in _ok(admin.get(url, params={"by": "site"}))["buckets"]}
    assert sites["Route North"]["worst"] == "ok" and sites["Route South"]["worst"] == "critical"
    groups_all = {b["id"]: b for b in _ok(admin.get(url))["buckets"]}
    assert ids["a"] in groups_all and ids["b"] in groups_all

    viewer = user_client(admin, "health-b-rollup", features=["monitoring"], read_groups=[ids["b"]])
    mine = _ok(viewer.get(url, params={"by": "site"}))["buckets"]
    # other-01 (South, critical) and clean-01 (no site, nothing stored); core-01's North is not theirs.
    assert {b["name"]: b["hosts"] for b in mine} == {"Route South": 1, "No site": 1}
    # The drill-down lists exactly what their counts name, from their group only.
    listed = {b["name"]: [h["hostname"] for h in b["flagged"]] for b in mine}
    assert listed == {"Route South": ["other-01"], "No site": []}
    assert [b["current"]["critical"] for b in mine if b["name"] == "Route South"] == [1]
    types = _ok(viewer.get(url, params={"by": "device_type"}))["buckets"]
    assert [(b["id"], b["hosts"]) for b in types] == [("cisco_ios", 2)]
    assert [h["hostname"] for h in types[0]["flagged"]] == ["other-01"]
    groups = _ok(viewer.get(url))["buckets"]
    assert [b["id"] for b in groups] == [ids["b"]]
    assert admin.get(url, params={"by": "region"}).status_code == 422
    assert admin.get(url, params={"hours": 0}).status_code == 422

    trend = "/api/monitoring/health-trend"
    everyone = _ok(admin.get(trend))
    assert (everyone["known"], everyone["healthy"], everyone["score"]) == (2, 1, 50.0)
    theirs = _ok(viewer.get(trend))
    # Their group only: other-01 (critical) and clean-01 (nothing stored).
    assert (theirs["hosts"], theirs["known"], theirs["score"]) == (2, 1, 0.0)
    assert admin.get(trend, params={"hours": 721}).status_code == 422
    outsider = user_client(admin, "health-no-monitoring", features=["inventory"], read_groups=[ids["b"]])
    assert outsider.get(trend).status_code == 403
