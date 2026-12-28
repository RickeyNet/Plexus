"""HTTP-level tests for the monitoring routes.

Covers:
  * alert rules CRUD + validation (name/metric required, operator allowlist),
    compound conditions, site / tag / device type scope and the schedule
  * alert suppressions CRUD + active_only filtering
  * alert acknowledge / bulk-acknowledge / acknowledge-matching / resolve-matching
  * the alert lifecycle: resolve, an acknowledgement that expires, owner,
    notes, the state and owner filters (and their object scope)
  * the alert detail (its host, source link and rule; object scope)
  * auth gate on the router

Complements tests/test_monitoring.py, which exercises the poll-cycle logic
directly; this file goes through the FastAPI app with a real session.
"""

from __future__ import annotations

import asyncio

import netcontrol.app as app_module
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import monitored_hosts

import pg_raw
from mcp_helpers import user_client

# ── Helpers ──────────────────────────────────────────────────────────────────


class _CsrfClient:
    """Wraps TestClient to auto-include CSRF token on mutating requests."""

    def __init__(self, client, csrf_token):
        self._client = client
        self._csrf = csrf_token

    def _merge_headers(self, kw):
        h = kw.pop("headers", {})
        h["X-CSRF-Token"] = self._csrf
        kw["headers"] = h

    def get(self, url, **kw):
        return self._client.get(url, **kw)

    def post(self, url, **kw):
        self._merge_headers(kw)
        return self._client.post(url, **kw)

    def put(self, url, **kw):
        self._merge_headers(kw)
        return self._client.put(url, **kw)

    def delete(self, url, **kw):
        self._merge_headers(kw)
        return self._client.delete(url, **kw)


def _auth_client(monkeypatch, request):
    """TestClient with lifespan run, logged in as the bootstrap admin."""
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-monitoring")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))

    resp = client.post(
        "/api/auth/login",
        json={
            "username": "admin",
            "password": "netcontrol",
        },
    )
    csrf_token = resp.json().get("csrf_token", "")
    return _CsrfClient(client, csrf_token)


def _seed_alert(severity: str = "warning") -> int:
    """Insert group → host → alert directly; there is no create-alert API.

    Uses a raw autocommit connection on a private loop so the rows are
    committed before the app (running on the TestClient's loop) reads them.
    """

    async def _seed() -> int:
        conn = await pg_raw.connect()
        try:
            group_id = await conn.fetchval("INSERT INTO inventory_groups (name) VALUES ('api-test') RETURNING id")
            host_id = await conn.fetchval(
                "INSERT INTO hosts (group_id, hostname, ip_address) VALUES ($1, 'sw1', '10.9.9.1') RETURNING id",
                group_id,
            )
            return await conn.fetchval(
                """INSERT INTO monitoring_alerts
                   (host_id, alert_type, metric, message, severity, original_severity, dedup_key)
                   VALUES ($1, 'threshold', 'cpu', 'cpu high', $2, $3, $4) RETURNING id""",
                host_id,
                severity,
                severity,
                f"{host_id}:cpu:threshold",
            )
        finally:
            await conn.close()

    return asyncio.run(_seed())


# ── Auth gate ────────────────────────────────────────────────────────────────


def test_monitoring_routes_require_auth(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-noauth")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    resp = client.get("/api/monitoring/rules")
    assert resp.status_code == 401


# ── Alert rules CRUD ─────────────────────────────────────────────────────────


def test_rule_create_list_get(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.post(
        "/api/monitoring/rules",
        json={
            "name": "high cpu",
            "metric": "cpu",
            "operator": ">=",
            "value": 85,
        },
    )
    assert resp.status_code == 201
    rule_id = resp.json()["id"]

    listed = client.get("/api/monitoring/rules").json()
    assert any(r["id"] == rule_id for r in listed)

    fetched = client.get(f"/api/monitoring/rules/{rule_id}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "high cpu"
    assert fetched.json()["metric"] == "cpu"


def test_rule_create_requires_name_and_metric(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    assert (
        client.post(
            "/api/monitoring/rules",
            json={
                "metric": "cpu",
                "value": 85,
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/monitoring/rules",
            json={
                "name": "no metric",
                "value": 85,
            },
        ).status_code
        == 400
    )


def test_rule_create_rejects_unknown_operator(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.post(
        "/api/monitoring/rules",
        json={
            "name": "bad op",
            "metric": "cpu",
            "operator": "~=",
            "value": 1,
        },
    )
    assert resp.status_code == 400


def test_rule_create_rejects_non_numeric_value(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.post(
        "/api/monitoring/rules",
        json={
            "name": "bad value",
            "metric": "cpu",
            "value": "not-a-number",
        },
    )
    assert resp.status_code == 400


def test_rule_update_and_delete(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    rule_id = client.post(
        "/api/monitoring/rules",
        json={
            "name": "to update",
            "metric": "cpu",
            "value": 85,
        },
    ).json()["id"]

    updated = client.put(f"/api/monitoring/rules/{rule_id}", json={"value": 95})
    assert updated.status_code == 200
    assert updated.json()["value"] == 95

    assert client.delete(f"/api/monitoring/rules/{rule_id}").status_code == 200
    assert client.get(f"/api/monitoring/rules/{rule_id}").status_code == 404


def test_rule_capacity_threshold(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    base = {"name": "days to full", "metric": "if_days_to_threshold", "operator": "<=", "value": 30}

    def _stored(rule_id: int):
        return client.get(f"/api/monitoring/rules/{rule_id}").json()["capacity_threshold_pct"]

    def _create(**fields) -> int:
        resp = client.post("/api/monitoring/rules", json={**base, **fields})
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]

    def _update(rule_id: int, **fields) -> None:
        resp = client.put(f"/api/monitoring/rules/{rule_id}", json=fields)
        assert resp.status_code == 200, resp.text

    def _refused(resp) -> None:
        assert resp.status_code == 400, resp.text
        assert "capacity_threshold_pct" in resp.json()["error"]["message"]

    assert _stored(_create()) == 80
    assert _stored(_create(capacity_threshold_pct=1000)) == 1000
    rule_id = _create(capacity_threshold_pct=90)
    assert _stored(rule_id) == 90

    # An edit that does not name it keeps it, also one that repeats the metric.
    _update(rule_id, value=14)
    assert _stored(rule_id) == 90
    _update(rule_id, metric="if_days_to_threshold")
    assert _stored(rule_id) == 90
    _update(rule_id, capacity_threshold_pct=75)
    assert _stored(rule_id) == 75

    for bad in (0, -5, 1000.5, "lots"):
        _refused(client.post("/api/monitoring/rules", json={**base, "capacity_threshold_pct": bad}))
        _refused(client.put(f"/api/monitoring/rules/{rule_id}", json={"capacity_threshold_pct": bad}))
    assert _stored(rule_id) == 75

    # Only the days-to-threshold metric takes one.
    other = {"name": "high cpu", "metric": "cpu", "value": 85}
    _refused(client.post("/api/monitoring/rules", json={**other, "capacity_threshold_pct": 90}))
    other_id = _create(**other, operator=">=")
    assert _stored(other_id) is None
    _refused(client.put(f"/api/monitoring/rules/{other_id}", json={"capacity_threshold_pct": 90}))
    _refused(client.put(f"/api/monitoring/rules/{rule_id}", json={"metric": "cpu", "capacity_threshold_pct": 90}))
    assert _stored(rule_id) == 75

    # A change to another metric clears it, and a change back starts at the default.
    _update(rule_id, metric="cpu")
    assert _stored(rule_id) is None
    _update(rule_id, metric="if_days_to_threshold")
    assert _stored(rule_id) == 80


def test_rule_update_edits_fields_and_clears_scope(monkeypatch, request):
    client = _auth_client(monkeypatch, request)

    async def _seed_host() -> int:
        conn = await pg_raw.connect()
        try:
            group_id = await conn.fetchval("INSERT INTO inventory_groups (name) VALUES ('rule-scope') RETURNING id")
            return await conn.fetchval(
                "INSERT INTO hosts (group_id, hostname, ip_address) VALUES ($1, 'rule-host', '192.0.2.21') RETURNING id",
                group_id,
            )
        finally:
            await conn.close()

    host_id = asyncio.run(_seed_host())
    rule_id = client.post(
        "/api/monitoring/rules",
        json={"name": "scoped", "metric": "cpu", "value": 85, "host_id": host_id, "channel_ids": ["ops"]},
    ).json()["id"]
    assert client.get(f"/api/monitoring/rules/{rule_id}").json()["host_id"] == host_id

    updated = client.put(
        f"/api/monitoring/rules/{rule_id}",
        json={
            "name": "renamed",
            "metric": "memory",
            "operator": ">",
            "value": 70,
            "severity": "critical",
            "cooldown_minutes": 30,
            "host_id": None,
            "group_id": None,
            "channel_ids": [],
        },
    )
    assert updated.status_code == 200
    rule = updated.json()
    assert (rule["name"], rule["metric"], rule["operator"], rule["value"]) == ("renamed", "memory", ">", 70)
    assert (rule["severity"], rule["cooldown_minutes"]) == ("critical", 30)
    assert rule["host_id"] is None and rule["group_id"] is None
    assert rule["channel_ids"] == "[]"


def test_rule_update_rejects_bad_fields(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    rule_id = client.post("/api/monitoring/rules", json={"name": "strict", "metric": "cpu", "value": 85}).json()["id"]
    for body in ({"name": "  "}, {"metric": ""}, {"operator": "~="}, {"value": "not-a-number"}):
        assert client.put(f"/api/monitoring/rules/{rule_id}", json=body).status_code == 400
    assert client.get(f"/api/monitoring/rules/{rule_id}").json()["name"] == "strict"


def test_rule_refuses_an_unknown_metric_severity_or_type(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    base = {"name": "strict", "metric": "cpu", "value": 85}
    bad = (
        ("metric", "cpu_pct"),
        ("severity", "urgent"),
        ("escalate_to", "page"),
        ("rule_type", "anomaly"),
    )
    for field, value in bad:
        resp = client.post("/api/monitoring/rules", json={**base, field: value})
        assert resp.status_code == 400 and field in resp.json()["error"]["message"]
    created = client.post(
        "/api/monitoring/rules",
        json={**base, "metric": "route_count", "severity": "info", "escalate_to": "warning", "rule_type": "threshold"},
    )
    assert created.status_code == 201
    rule_id = created.json()["id"]
    for metric in ("if_utilization_pct", "ups_runtime_minutes", "fw_pf_states", "module_down", "bgp_peer_down"):
        assert client.put(f"/api/monitoring/rules/{rule_id}", json={"metric": metric}).status_code == 200, metric
    for field, value in bad:
        resp = client.put(f"/api/monitoring/rules/{rule_id}", json={field: value})
        assert resp.status_code == 400 and field in resp.json()["error"]["message"]
    rule = client.get(f"/api/monitoring/rules/{rule_id}").json()
    assert (rule["metric"], rule["severity"], rule["escalate_to"]) == ("bgp_peer_down", "info", "warning")


def test_rule_levels_reset_and_duration_are_saved_and_checked(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    base = {"name": "two levels", "metric": "cpu", "operator": ">=", "value": 80}
    resp = client.post(
        "/api/monitoring/rules", json={**base, "critical_value": 95, "reset_value": 70, "duration_minutes": 10}
    )
    assert resp.status_code == 201
    rule_id = resp.json()["id"]
    rule = client.get(f"/api/monitoring/rules/{rule_id}").json()
    assert (rule["critical_value"], rule["reset_value"], rule["duration_minutes"]) == (95.0, 70.0, 10)
    # A critical level below the trigger, a reset above it, a level on a no-data rule.
    for bad in ({"critical_value": 60}, {"reset_value": 85}, {"rule_type": "no_data"}):
        assert client.put(f"/api/monitoring/rules/{rule_id}", json=bad).status_code == 400, bad
    # Cleared levels: one level again.
    cleared = client.put(f"/api/monitoring/rules/{rule_id}", json={"critical_value": None, "reset_value": ""})
    assert cleared.status_code == 200
    assert (cleared.json()["critical_value"], cleared.json()["reset_value"]) == (None, None)
    no_data = client.post("/api/monitoring/rules", json={**base, "name": "silent", "rule_type": "no_data"})
    assert no_data.status_code == 201


def test_rule_test_replays_the_stored_samples(monkeypatch, request):
    from datetime import UTC, datetime, timedelta

    client = _auth_client(monkeypatch, request)

    async def _seed() -> int:
        group_id = await db.create_group("replay")
        host_id = await db.add_host(group_id, "core-1", "192.0.2.20")
        start = datetime.now(UTC) - timedelta(minutes=60)
        for i, value in enumerate([50, 85, 85, 97, 60, 50]):
            at = (start + timedelta(minutes=5 * i)).isoformat()
            await db.create_metric_samples_batch([(host_id, "cpu_percent", "{}", float(value))], sampled_at=at)
        return host_id

    host_id = asyncio.run(_seed())
    rule = {"metric": "cpu", "operator": ">=", "value": 80, "critical_value": 95, "consecutive": 2, "host_id": host_id}
    resp = client.post("/api/monitoring/rules/test", json={**rule, "hours": 2})
    assert resp.status_code == 200
    body = resp.json()
    assert body["firing_hosts"] == 1 and body["firings"] == 1
    [host] = body["hosts"]
    assert host["hostname"] == "core-1" and host["samples"] == 6
    [firing] = host["firings"]
    assert firing["severity"] == "critical" and firing["peak"] == 97.0 and firing["ended_at"]
    # Nothing was stored or raised.
    assert client.get("/api/monitoring/rules").json() == []
    # A no-data rule over the same history: the hour after the last sample.
    silent = client.post(
        "/api/monitoring/rules/test", json={"metric": "cpu", "rule_type": "no_data", "host_id": host_id, "hours": 2}
    ).json()
    assert silent["hosts"][0]["firings"] and silent["hosts"][0]["firings"][-1]["ended_at"] is None
    # A bad window, a per-interface metric, levels that do not fit.
    for bad in (
        {**rule, "hours": 49},
        {**rule, "metric": "if_utilization_pct"},
        {**rule, "critical_value": 10},
    ):
        assert client.post("/api/monitoring/rules/test", json=bad).status_code == 400, bad


def test_rule_compound_conditions_scope_and_schedule_are_saved_and_checked(monkeypatch, request):
    client = _auth_client(monkeypatch, request)

    async def _seed() -> tuple[int, int]:
        site = await db.create_geo_site("Site Bravo")
        tag = await db.create_tag(name="edge")
        return site["id"], tag["id"]

    site_id, tag_id = asyncio.run(_seed())
    conditions = {
        "match": "all",
        "groups": [{"match": "any", "conditions": [{"metric": "memory", "operator": ">=", "value": "90"}]}],
    }
    body = {
        "name": "busy edge",
        "metric": "cpu",
        "operator": ">=",
        "value": 80,
        "conditions": conditions,
        "site_id": site_id,
        "tag_id": tag_id,
        "device_type": "cisco_ios",
        "schedule_days": 31,
        "schedule_start": "8:00",
        "schedule_end": "18:00",
        "schedule_time_zone": "Europe/Amsterdam",
    }
    resp = client.post("/api/monitoring/rules", json=body)
    assert resp.status_code == 201, resp.text
    rule_id = resp.json()["id"]
    rule = client.get(f"/api/monitoring/rules/{rule_id}").json()
    assert rule["conditions"]["groups"][0]["conditions"][0] == {"metric": "memory", "operator": ">=", "value": 90.0}
    assert (rule["site_name"], rule["tag_name"], rule["device_type"]) == ("Site Bravo", "edge", "cisco_ios")
    assert (rule["schedule_days"], rule["schedule_start"], rule["schedule_end"]) == (31, "08:00", "18:00")
    assert rule["schedule_time_zone"] == "Europe/Amsterdam"
    # An update of one schedule field keeps the others; clearing works.
    resp = client.put(f"/api/monitoring/rules/{rule_id}", json={"schedule_end": "20:00"})
    assert resp.status_code == 200 and resp.json()["schedule_start"] == "08:00"
    cleared = client.put(
        f"/api/monitoring/rules/{rule_id}",
        json={
            "conditions": None,
            "site_id": None,
            "tag_id": "",
            "device_type": "",
            "schedule_start": "",
            "schedule_end": "",
        },
    ).json()
    assert cleared["conditions"] is None and cleared["site_id"] is None and cleared["tag_id"] is None
    assert (cleared["device_type"], cleared["schedule_start"], cleared["schedule_end"]) == ("", "", "")
    for bad in (
        {"site_id": 999999},
        {"tag_id": 999999},
        {"device_type": "Cisco IOS!"},
        {"schedule_start": "09:00"},
        {"schedule_time_zone": "Nowhere/Town", "schedule_start": "09:00", "schedule_end": "10:00"},
        {"conditions": {"groups": [{"conditions": [{"metric": "nope", "operator": ">", "value": 1}]}]}},
        {"conditions": conditions, "reset_value": 70},
    ):
        assert client.put(f"/api/monitoring/rules/{rule_id}", json=bad).status_code == 400, bad


def test_rule_test_replays_compound_conditions_and_the_narrowed_scope(monkeypatch, request):
    from datetime import UTC, datetime, timedelta

    client = _auth_client(monkeypatch, request)

    async def _seed() -> tuple[int, int]:
        group_id = await db.create_group("compound")
        host_id = await db.add_host(group_id, "core-2", "192.0.2.21")
        other_id = await db.add_host(group_id, "core-3", "192.0.2.22", device_type="arista_eos")
        start = datetime.now(UTC) - timedelta(minutes=60)
        for i, (cpu, memory) in enumerate([(90, 50), (90, 95), (90, 95), (90, 50), (90, 50)]):
            at = start + timedelta(minutes=5 * i)
            for hid in (host_id, other_id):
                await db.create_metric_samples_batch(
                    [(hid, "cpu_percent", "{}", float(cpu))], sampled_at=at.isoformat()
                )
                await db.create_metric_samples_batch(
                    [(hid, "memory_percent", "{}", float(memory))], sampled_at=(at - timedelta(seconds=5)).isoformat()
                )
        return group_id, host_id

    group_id, host_id = asyncio.run(_seed())
    rule = {
        "metric": "cpu",
        "operator": ">=",
        "value": 80,
        "group_id": group_id,
        "device_type": "cisco_ios",
        "conditions": {"groups": [{"conditions": [{"metric": "memory", "operator": ">=", "value": 90}]}]},
        "hours": 2,
    }
    body = client.post("/api/monitoring/rules/test", json=rule).json()
    # Only the cisco_ios host, and one stretch: while memory was high too.
    [host] = body["hosts"]
    assert host["host_id"] == host_id
    [firing] = host["firings"]
    assert firing["ended_at"] and firing["polls"] == 2
    # Without the condition the rule holds the whole hour.
    plain = client.post("/api/monitoring/rules/test", json={**rule, "conditions": None}).json()
    assert plain["hosts"][0]["firings"][0]["ended_at"] is None


def test_rule_update_missing_returns_404(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    assert client.put("/api/monitoring/rules/99999", json={"value": 1}).status_code == 404
    assert client.delete("/api/monitoring/rules/99999").status_code == 404


# ── Suppressions CRUD ────────────────────────────────────────────────────────


def test_suppression_create_list_delete(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.post(
        "/api/monitoring/suppressions",
        json={
            "name": "maintenance",
            "ends_at": "2099-01-01T00:00:00",
            "metric": "cpu",
        },
    )
    assert resp.status_code == 201
    sup_id = resp.json()["id"]

    listed = client.get("/api/monitoring/suppressions").json()
    assert any(s["id"] == sup_id for s in listed)

    assert client.delete(f"/api/monitoring/suppressions/{sup_id}").status_code == 200
    listed = client.get("/api/monitoring/suppressions").json()
    assert not any(s["id"] == sup_id for s in listed)


def test_suppression_requires_ends_at(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.post("/api/monitoring/suppressions", json={"name": "no end"})
    assert resp.status_code == 400


def test_suppression_rejects_end_not_after_start(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    for ends_at in ("2099-01-01 00:00:00", "2099-01-02 00:00:00"):
        resp = client.post(
            "/api/monitoring/suppressions",
            json={"name": "backwards", "starts_at": "2099-01-02 00:00:00", "ends_at": ends_at},
        )
        assert resp.status_code == 400
        assert "after starts_at" in resp.json()["error"]["message"]

    resp = client.post(
        "/api/monitoring/suppressions",
        json={"name": "garbled", "starts_at": "not-a-date", "ends_at": "2099-01-02 00:00:00"},
    )
    assert resp.status_code == 400

    resp = client.post(
        "/api/monitoring/suppressions",
        json={"name": "forwards", "starts_at": "2099-01-01 00:00:00", "ends_at": "2099-01-02 00:00:00"},
    )
    assert resp.status_code == 201


def test_availability_transitions_filter_by_group_and_days(monkeypatch, request):
    client = _auth_client(monkeypatch, request)

    async def _seed() -> tuple[int, int]:
        conn = await pg_raw.connect()
        try:
            ids = []
            for name, ip in (("avail-a", "192.0.2.11"), ("avail-b", "192.0.2.12")):
                group_id = await conn.fetchval("INSERT INTO inventory_groups (name) VALUES ($1) RETURNING id", name)
                host_id = await conn.fetchval(
                    "INSERT INTO hosts (group_id, hostname, ip_address) VALUES ($1, $2, $3) RETURNING id",
                    group_id,
                    name,
                    ip,
                )
                await conn.execute(
                    """INSERT INTO availability_transitions (host_id, entity_type, old_state, new_state)
                       VALUES ($1, 'host', 'up', 'down')""",
                    host_id,
                )
                ids.append(group_id)
            # An old transition in the first group, outside a 7 day window.
            await conn.execute(
                """INSERT INTO availability_transitions (host_id, entity_type, old_state, new_state, transition_at)
                   SELECT id, 'host', 'unknown', 'up', '2000-01-01 00:00:00' FROM hosts WHERE group_id = $1""",
                ids[0],
            )
            return ids[0], ids[1]
        finally:
            await conn.close()

    group_a, group_b = asyncio.run(_seed())

    everything = client.get("/api/availability/transitions").json()["transitions"]
    assert {t["hostname"] for t in everything} >= {"avail-a", "avail-b"}

    in_a = client.get(f"/api/availability/transitions?group_id={group_a}").json()["transitions"]
    assert [t["hostname"] for t in in_a] == ["avail-a", "avail-a"]

    recent_a = client.get(f"/api/availability/transitions?group_id={group_a}&days=7").json()["transitions"]
    assert [(t["old_state"], t["new_state"]) for t in recent_a] == [("up", "down")]
    assert recent_a[0]["transition_at"]

    in_b = client.get(f"/api/availability/transitions?group_id={group_b}&days=7").json()["transitions"]
    assert [t["hostname"] for t in in_b] == ["avail-b"]


def test_availability_transitions_start_and_end_compare_as_times(monkeypatch, request):
    """``transition_at`` holds the ``NOW()`` default's text
    (``2026-01-02 10:00:00.5+00``); ``start`` and ``end`` are times in any
    ISO 8601 form, so a row on the boundary day is kept or left out by its
    time, not by how the two texts sort."""
    client = _auth_client(monkeypatch, request)

    async def _seed() -> int:
        conn = await pg_raw.connect()
        try:
            group_id = await conn.fetchval("INSERT INTO inventory_groups (name) VALUES ('avail-window') RETURNING id")
            host_id = await conn.fetchval(
                "INSERT INTO hosts (group_id, hostname, ip_address) VALUES ($1, 'avail-window', '192.0.2.21') RETURNING id",
                group_id,
            )
            for at, state in (
                ("2026-01-01 23:30:00.25+00", "down"),
                ("2026-01-02 10:00:00.5+00", "up"),
                ("2026-01-03 01:00:00.75+00", "down"),
            ):
                await conn.execute(
                    """INSERT INTO availability_transitions (host_id, entity_type, old_state, new_state, transition_at)
                       VALUES ($1, 'host', 'unknown', $2, $3)""",
                    host_id,
                    state,
                    at,
                )
            return host_id
        finally:
            await conn.close()

    host_id = asyncio.run(_seed())

    def times(**window: str) -> list[str]:
        resp = client.get("/api/availability/transitions", params={"host_id": host_id, **window})
        assert resp.status_code == 200, resp.text
        return [t["transition_at"][:10] for t in resp.json()["transitions"]]

    # The boundary day is inside a start at its midnight, with a T and a Z.
    assert times(start="2026-01-02T00:00:00Z") == ["2026-01-03", "2026-01-02"]
    assert times(end="2026-01-02T23:59:59Z") == ["2026-01-02", "2026-01-01"]
    # An offset counts: 11:00+02:00 is 09:00 UTC, before the 10:00 row.
    assert times(start="2026-01-02T11:00:00+02:00") == ["2026-01-03", "2026-01-02"]
    assert times(end="2026-01-02T11:00:00+02:00") == ["2026-01-01"]
    assert times(start="2026-01-02T13:00:00+02:00", end="2026-01-03T00:00:00Z") == []
    # A space for the T, and no offset (UTC).
    assert times(start="2026-01-02 09:00:00", end="2026-01-02 11:00:00") == ["2026-01-02"]

    for name in ("start", "end"):
        resp = client.get("/api/availability/transitions", params={"host_id": host_id, name: "yesterday"})
        assert resp.status_code == 400, resp.text
        assert resp.json()["error"]["message"] == f"Invalid {name}: give an ISO 8601 time such as 2026-07-09T10:00:00Z"


def test_suppression_active_only_filter(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    active = client.post(
        "/api/monitoring/suppressions",
        json={
            "name": "active",
            "ends_at": "2099-01-01T00:00:00",
        },
    ).json()["id"]
    expired = client.post(
        "/api/monitoring/suppressions",
        json={
            "name": "expired",
            "ends_at": "2000-01-01T00:00:00",
        },
    ).json()["id"]

    everything = {s["id"] for s in client.get("/api/monitoring/suppressions").json()}
    assert {active, expired} <= everything

    active_only = {s["id"] for s in client.get("/api/monitoring/suppressions?active_only=true").json()}
    assert active in active_only
    assert expired not in active_only


def test_repeating_suppression_api(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.post(
        "/api/monitoring/suppressions",
        json={
            "name": "monthly patching",
            "starts_at": "2000-01-01 02:00:00",
            "ends_at": "2000-01-01 04:00:00",
            "recurrence": "monthly",
        },
    )
    assert resp.status_code == 201, resp.text
    sup_id = resp.json()["id"]
    # Its first occurrence is long over, yet it still repeats.
    active_only = {s["id"]: s for s in client.get("/api/monitoring/suppressions?active_only=true").json()}
    assert active_only[sup_id]["recurrence"] == "monthly"
    assert "is_active" in active_only[sup_id]

    bad = (
        ({"recurrence": "yearly", "starts_at": "2099-01-01 00:00:00"}, "recurrence must be one of"),
        ({"recurrence": "weekly", "starts_at": "2099-01-01 00:00:00"}, "weekday_mask"),
        ({"recurrence": "daily"}, "starts_at is required"),
    )
    for extra, message in bad:
        resp = client.post(
            "/api/monitoring/suppressions",
            json={"name": "bad", "ends_at": "2099-01-01 01:00:00", **extra},
        )
        assert resp.status_code == 400, resp.text
        assert message in resp.json()["error"]["message"]


def test_maintenance_window_silence_and_sla_flags_api(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.post(
        "/api/maintenance-windows",
        json={
            "name": "quarterly reload",
            "start_at": "2099-01-15T01:00:00Z",
            "end_at": "2099-01-15T03:00:00Z",
            "recurrence": "monthly",
            "policy": "allow_changes",
            "silence_alerts": True,
            "exclude_from_sla": True,
        },
    )
    assert resp.status_code == 201, resp.text
    window_id = resp.json()["id"]
    window = client.get(f"/api/maintenance-windows/{window_id}").json()
    assert (window["silence_alerts"], window["exclude_from_sla"], window["recurrence"]) == (1, 1, "monthly")

    assert client.put(f"/api/maintenance-windows/{window_id}", json={"silence_alerts": False}).status_code == 200
    window = client.get(f"/api/maintenance-windows/{window_id}").json()
    assert (window["silence_alerts"], window["exclude_from_sla"]) == (0, 1)

    # A schedule change is checked as it will be stored.
    resp = client.put(f"/api/maintenance-windows/{window_id}", json={"recurrence": "weekly"})
    assert resp.status_code == 400


# ── Alert acknowledge ────────────────────────────────────────────────────────


def test_acknowledge_alert(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    alert_id = _seed_alert()

    open_alerts = client.get("/api/monitoring/alerts?acknowledged=false").json()
    assert any(a["id"] == alert_id for a in open_alerts)

    resp = client.post(f"/api/monitoring/alerts/{alert_id}/acknowledge")
    assert resp.status_code == 200

    open_alerts = client.get("/api/monitoring/alerts?acknowledged=false").json()
    assert not any(a["id"] == alert_id for a in open_alerts)
    acked = client.get("/api/monitoring/alerts?acknowledged=true").json()
    assert any(a["id"] == alert_id for a in acked)


def test_bulk_acknowledge(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    a1 = _seed_alert()

    resp = client.post(
        "/api/monitoring/alerts/bulk-acknowledge",
        json={
            "alert_ids": [a1],
        },
    )
    assert resp.status_code == 200
    assert resp.json()["acknowledged"] == 1


def test_alert_lifecycle_acknowledge_resolve_owner_and_notes(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    alert_id = _seed_alert()

    resp = client.post(
        f"/api/monitoring/alerts/{alert_id}/acknowledge", json={"expires_minutes": 120, "note": "Checking the uplink."}
    )
    assert resp.status_code == 200 and resp.json()["acknowledged"] is True
    alert = client.get(f"/api/monitoring/alerts/{alert_id}").json()["alert"]
    assert alert["state"] == "acknowledged" and alert["ack_expires_at"]
    assert client.get("/api/monitoring/alerts?state=acknowledged").json()[0]["id"] == alert_id
    assert client.get("/api/monitoring/alerts?state=open").json() == []

    # Owner: an existing user, or none; anyone else is refused.
    assert client.put(f"/api/monitoring/alerts/{alert_id}/owner", json={"owner": "admin"}).json()["owner"] == "admin"
    assert client.put(f"/api/monitoring/alerts/{alert_id}/owner", json={"owner": "nobody-here"}).status_code == 400
    assert [a["id"] for a in client.get("/api/monitoring/alerts?owner=admin").json()] == [alert_id]
    assert client.get("/api/monitoring/alerts?owner=").json() == []

    # Notes: kept oldest first, in the detail too.
    resp = client.post(f"/api/monitoring/alerts/{alert_id}/notes", json={"body": "Carrier ticket opened."})
    assert resp.status_code == 200 and resp.json()["author"] == "admin"
    assert client.post(f"/api/monitoring/alerts/{alert_id}/notes", json={"body": ""}).status_code == 422
    assert client.post(f"/api/monitoring/alerts/{alert_id}/notes", json={"body": "   "}).status_code == 400
    bodies = [n["body"] for n in client.get(f"/api/monitoring/alerts/{alert_id}/notes").json()]
    assert bodies == ["Checking the uplink.", "Carrier ticket opened."]
    assert [n["body"] for n in client.get(f"/api/monitoring/alerts/{alert_id}").json()["notes"]] == bodies

    # Resolve: resolved by the operator; acknowledging it again changes nothing.
    resp = client.post(f"/api/monitoring/alerts/{alert_id}/resolve", json={"note": "Fixed at the carrier."})
    assert resp.status_code == 200 and resp.json()["resolved"] is True
    alert = client.get(f"/api/monitoring/alerts/{alert_id}").json()["alert"]
    assert alert["state"] == "resolved" and alert["resolved_by"] == "admin" and alert["ack_expires_at"] is None
    assert client.post(f"/api/monitoring/alerts/{alert_id}/acknowledge").json()["acknowledged"] is False
    assert client.get("/api/monitoring/alerts?state=unresolved").json() == []
    assert len(client.get(f"/api/monitoring/alerts/{alert_id}/notes").json()) == 3

    # Bad input and unknown alerts.
    assert client.get("/api/monitoring/alerts?state=snoozed").status_code == 422
    too_long = {"expires_minutes": 30 * 24 * 60 + 1}
    assert client.post(f"/api/monitoring/alerts/{alert_id}/acknowledge", json=too_long).status_code == 422
    assert client.post("/api/monitoring/alerts/987654/resolve").status_code == 404
    assert client.put("/api/monitoring/alerts/987654/owner", json={"owner": ""}).status_code == 404
    assert client.get("/api/monitoring/alerts/987654/notes").status_code == 404


def test_bulk_resolve_and_bulk_acknowledge_with_expiry(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    alert_id = _seed_alert()
    resp = client.post("/api/monitoring/alerts/bulk-acknowledge", json={"alert_ids": [alert_id], "expires_minutes": 30})
    assert resp.json()["acknowledged"] == 1
    assert client.get(f"/api/monitoring/alerts/{alert_id}").json()["alert"]["ack_expires_at"]
    bad = {"alert_ids": [alert_id], "expires_minutes": "soon"}
    assert client.post("/api/monitoring/alerts/bulk-acknowledge", json=bad).status_code == 400

    assert client.post("/api/monitoring/alerts/bulk-resolve", json={"alert_ids": []}).status_code == 400
    assert client.post("/api/monitoring/alerts/bulk-resolve", json={"alert_ids": ["x"]}).status_code == 400
    resp = client.post("/api/monitoring/alerts/bulk-resolve", json={"alert_ids": [alert_id]})
    assert resp.status_code == 200 and resp.json()["resolved"] == 1
    assert client.get(f"/api/monitoring/alerts/{alert_id}").json()["alert"]["state"] == "resolved"


def test_alert_lifecycle_changes_follow_object_scope(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _match_world()
    reader = user_client(
        admin, "life-east-reader", features=["monitoring", "monitoring.write"], read_groups=[w["east"]]
    )
    alert = w["a1"]
    # Readable, not writable: 403 on every change; notes can be read.
    assert reader.post(f"/api/monitoring/alerts/{alert}/resolve").status_code == 403
    assert reader.put(f"/api/monitoring/alerts/{alert}/owner", json={"owner": ""}).status_code == 403
    assert reader.post(f"/api/monitoring/alerts/{alert}/notes", json={"body": "x"}).status_code == 403
    assert reader.get(f"/api/monitoring/alerts/{alert}/notes").status_code == 200
    # Another group's alert: the same 404 as an unknown one.
    assert reader.get(f"/api/monitoring/alerts/{w['a6']}/notes").status_code == 404
    assert reader.post(f"/api/monitoring/alerts/{w['a6']}/resolve").status_code == 404
    # Bulk resolve skips what the caller cannot change.
    assert reader.post("/api/monitoring/alerts/bulk-resolve", json={"alert_ids": [alert]}).json()["resolved"] == 0
    assert _alert_rows()[alert]["acknowledged"] == 0


def test_bulk_acknowledge_requires_ids(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.post("/api/monitoring/alerts/bulk-acknowledge", json={"alert_ids": []})
    assert resp.status_code == 400


def test_monitoring_summary_shape(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.get("/api/monitoring/summary")
    assert resp.status_code == 200
    assert isinstance(resp.json(), dict)


# ── Acknowledge every matching alert ─────────────────────────────────────────


def _alert_rows() -> dict[int, dict]:
    rows = asyncio.run(pg_raw.fetch("SELECT * FROM monitoring_alerts"))
    return {int(r["id"]): dict(r) for r in rows}


def _match_world() -> dict[str, int]:
    """Groups east and west; hosts core-sw and branch-sw (east) and
    west-sw (west); alerts a1..a6 of every filter kind, a4 acknowledged by
    an operator already."""

    async def _seed() -> dict[str, int]:
        w: dict[str, int] = {}
        w["east"] = await db.create_group("match-east")
        w["west"] = await db.create_group("match-west")
        w["core"] = await db.add_host(w["east"], "core-sw.example.com", "192.0.2.31")
        w["branch"] = await db.add_host(w["east"], "branch-sw.example.com", "192.0.2.32")
        w["westhost"] = await db.add_host(w["west"], "west-sw.example.com", "198.51.100.33")
        alerts = {
            "a1": ("core", "cpu", "warning", "CPU at 91%"),
            "a2": ("core", "memory", "critical", "Memory at 97%"),
            "a3": ("branch", "meraki wireless", "warning", "Access point offline"),
            "a4": ("branch", "cpu", "warning", "CPU at 93%"),
            "a5": ("branch", "route_churn", "info", "Route table changed by 40 routes"),
            "a6": ("westhost", "cpu", "warning", "CPU at 92%"),
        }
        for key, (host, metric, severity, message) in alerts.items():
            w[key] = await db.create_monitoring_alert(
                w[host], None, "threshold", metric, message, severity, dedup_key=f"match:{key}", notify=False
            )
        await db.acknowledge_monitoring_alert(w["a4"], "night-shift")
        return w

    return asyncio.run(_seed())


_OPEN_KEYS = {"a1", "a2", "a3", "a5", "a6"}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"severity": "critical"}, {"a2"}),
        ({"source": "meraki"}, {"a3"}),
        ({"metric": "route_churn"}, {"a5"}),
        ({"q": "core-sw"}, {"a1", "a2"}),
        ({"q": "offline"}, {"a3"}),
        ({"host_id": "branch"}, {"a3", "a5"}),
        ({"severity": "warning", "metric": "cpu"}, {"a1", "a6"}),
        ({}, _OPEN_KEYS),
    ],
)
def test_acknowledge_matching_honours_each_filter(monkeypatch, request, body, expected):
    client = _auth_client(monkeypatch, request)
    w = _match_world()
    if "host_id" in body:
        body = {**body, "host_id": w[body["host_id"]]}
    before = _alert_rows()

    resp = client.post("/api/monitoring/alerts/acknowledge-matching", json=body)
    assert resp.status_code == 200, resp.text
    done = resp.json()
    assert isinstance(done.pop("change_id"), int)
    assert done == {"ok": True, "acknowledged": len(expected)}

    after = _alert_rows()
    for key in ("a1", "a2", "a3", "a4", "a5", "a6"):
        row = after[w[key]]
        if key in expected:
            assert row["acknowledged"] == 1 and row["acknowledged_by"] == "admin", key
        else:
            # Not matched, or acknowledged before: untouched.
            assert row == before[w[key]], key
    assert after[w["a4"]]["acknowledged_by"] == "night-shift"


def test_acknowledge_matching_covers_more_than_one_page_and_the_bulk_limit(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    alert_id = _seed_alert()

    async def _more() -> None:
        conn = await pg_raw.connect()
        try:
            host_id = await conn.fetchval("SELECT host_id FROM monitoring_alerts WHERE id = $1", alert_id)
            await conn.execute(
                """INSERT INTO monitoring_alerts
                   (host_id, alert_type, metric, message, severity, original_severity, dedup_key)
                   SELECT $1, 'threshold', 'cpu', 'cpu high ' || g, 'warning', 'warning', 'many:' || g
                   FROM generate_series(1, 1204) g""",
                host_id,
            )
        finally:
            await conn.close()

    asyncio.run(_more())
    page = client.get("/api/monitoring/alerts?acknowledged=false&with_total=true").json()
    assert page["total"] == 1205 and len(page["alerts"]) == 200

    resp = client.post("/api/monitoring/alerts/acknowledge-matching", json={"metric": "cpu"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["acknowledged"] == 1205
    assert client.get("/api/monitoring/alerts?acknowledged=false&with_total=true").json()["total"] == 0
    # Nothing left to acknowledge: the count is exact.
    assert client.post("/api/monitoring/alerts/acknowledge-matching", json={}).json()["acknowledged"] == 0


def test_acknowledge_matching_refuses_bad_filters(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    assert (
        client.post("/api/monitoring/alerts/acknowledge-matching", json={"source": "Not A Source"}).status_code == 422
    )
    assert client.post("/api/monitoring/alerts/acknowledge-matching", json={"q": "x" * 201}).status_code == 422


def test_acknowledge_matching_skips_hosts_the_caller_cannot_change(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _match_world()
    writer = user_client(
        admin, "match-east-writer", features=["monitoring", "monitoring.write"], write_groups=[w["east"]]
    )
    reader = user_client(
        admin, "match-east-reader", features=["monitoring", "monitoring.write"], read_groups=[w["east"]]
    )

    # Read-only on east, nothing writable: nothing acknowledged.
    resp = reader.post("/api/monitoring/alerts/acknowledge-matching", json={})
    assert resp.status_code == 200 and resp.json()["acknowledged"] == 0

    resp = writer.post("/api/monitoring/alerts/acknowledge-matching", json={"metric": "cpu"})
    assert resp.status_code == 200 and resp.json()["acknowledged"] == 1
    rows = _alert_rows()
    assert rows[w["a1"]]["acknowledged_by"] == "match-east-writer"
    # The west host's cpu alert is outside the writer's groups: left open.
    assert rows[w["a6"]]["acknowledged"] == 0
    # A filter on a host outside the scope matches nothing.
    resp = writer.post("/api/monitoring/alerts/acknowledge-matching", json={"host_id": w["westhost"]})
    assert resp.json()["acknowledged"] == 0 and _alert_rows()[w["a6"]]["acknowledged"] == 0


_RESOLVE_URL = "/api/monitoring/alerts/resolve-matching"


def _resolve_matching(client, body: dict) -> int:
    """Preview, then resolve as the UI does; both give the same count."""
    preview = client.post(_RESOLVE_URL, json={**body, "preview": True})
    assert preview.status_code == 200, preview.text
    done = client.post(_RESOLVE_URL, json={**body, "max_id": preview.json()["max_id"]})
    assert done.status_code == 200, done.text
    assert done.json()["resolved"] == preview.json()["matching"]
    return done.json()["resolved"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"severity": "critical"}, {"a2"}),
        ({"source": "meraki"}, {"a3"}),
        ({"metric": "route_churn"}, {"a5"}),
        ({"q": "core-sw"}, {"a1", "a2"}),
        ({"host_id": "branch"}, {"a3", "a4", "a5"}),
        ({"owner": "nobody-here"}, set()),
        ({"state": "open"}, _OPEN_KEYS),
        ({"state": "acknowledged"}, {"a4"}),
        ({"state": "unresolved"}, _OPEN_KEYS | {"a4"}),
        ({"state": "resolved"}, set()),
        ({}, _OPEN_KEYS | {"a4"}),
    ],
)
def test_resolve_matching_honours_each_filter_and_the_state(monkeypatch, request, body, expected):
    client = _auth_client(monkeypatch, request)
    w = _match_world()
    if "host_id" in body:
        body = {**body, "host_id": w[body["host_id"]]}
    before = _alert_rows()

    assert _resolve_matching(client, body) == len(expected)

    after = _alert_rows()
    for key in ("a1", "a2", "a3", "a4", "a5", "a6"):
        row = after[w[key]]
        if key in expected:
            assert row["state"] == "resolved" and row["resolved_by"] == "admin", key
            assert row["acknowledged_by"] == ("night-shift" if key == "a4" else "admin"), key
        else:
            assert row == before[w[key]], key


def test_resolve_matching_resolves_10000_alerts_and_audits_once(monkeypatch, request):
    from netcontrol.routes import monitoring

    client = _auth_client(monkeypatch, request)
    audits: list[tuple] = []

    async def record(*args, **kwargs):
        audits.append((args, kwargs))

    alert_id = _seed_alert()

    async def _insert(first: int, last: int) -> None:
        conn = await pg_raw.connect()
        try:
            host_id = await conn.fetchval("SELECT host_id FROM monitoring_alerts WHERE id = $1", alert_id)
            await conn.execute(
                """INSERT INTO monitoring_alerts
                   (host_id, alert_type, metric, message, severity, original_severity, dedup_key)
                   SELECT $1, 'threshold', 'cpu', 'cpu high ' || g, 'warning', 'warning', 'many:' || g
                   FROM generate_series($2::int, $3::int) g""",
                host_id,
                first,
                last,
            )
        finally:
            await conn.close()

    asyncio.run(_insert(1, 9999))
    monkeypatch.setattr(monitoring, "_audit", record)

    preview = client.post(_RESOLVE_URL, json={"metric": "cpu", "preview": True}).json()
    assert preview["matching"] == 10000 and not audits
    assert client.get("/api/monitoring/alerts?state=unresolved&with_total=true").json()["total"] == 10000
    # Raised after the confirmation appeared: left open.
    asyncio.run(_insert(10001, 10001))

    resp = client.post(_RESOLVE_URL, json={"metric": "cpu", "max_id": preview["max_id"]})
    assert resp.json()["resolved"] == 10000
    assert client.get("/api/monitoring/alerts?state=unresolved&with_total=true").json()["total"] == 1
    assert len(audits) == 1
    assert audits[0][0] == ("monitoring", "alerts.matching_resolved")
    assert audits[0][1]["detail"] == "count=10000 filters: metric='cpu'"


def test_resolve_matching_keeps_the_subject_filter(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    w = _match_world()
    assert _resolve_matching(client, {"subject_kind": "certificate", "subject_ref": "scan:12"}) == 0
    assert _alert_rows()[w["a1"]]["state"] == "open"


def test_resolve_matching_skips_hosts_the_caller_cannot_change(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _match_world()
    writer = user_client(
        admin, "resolve-east-writer", features=["monitoring", "monitoring.write"], write_groups=[w["east"]]
    )
    reader = user_client(
        admin, "resolve-east-reader", features=["monitoring", "monitoring.write"], read_groups=[w["east"]]
    )
    viewer = user_client(admin, "resolve-viewer", features=["monitoring"], write_groups=[w["east"]])

    assert viewer.post(_RESOLVE_URL, json={}).status_code == 403
    assert _resolve_matching(reader, {}) == 0
    assert _resolve_matching(writer, {"host_id": w["westhost"]}) == 0
    assert _resolve_matching(writer, {"metric": "cpu"}) == 2
    rows = _alert_rows()
    assert rows[w["a1"]]["resolved_by"] == "resolve-east-writer" and rows[w["a4"]]["state"] == "resolved"
    assert rows[w["a6"]]["state"] == "open"


def test_resolve_matching_refuses_bad_filters(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    assert client.post(_RESOLVE_URL, json={"state": "closed"}).status_code == 422
    assert client.post(_RESOLVE_URL, json={"q": "x" * 201}).status_code == 422


# ── Alert detail ─────────────────────────────────────────────────────────────


_CHANGES_URL = "/api/monitoring/alert-changes"
_STATE_COLUMNS = (
    "state",
    "acknowledged",
    "acknowledged_by",
    "acknowledged_at",
    "ack_expires_at",
    "resolved_at",
    "resolved_by",
    "cleared_at",
)


def _alert_states(w: dict[str, int], *keys: str) -> dict[str, tuple]:
    rows = _alert_rows()
    return {key: tuple(rows[w[key]][col] for col in _STATE_COLUMNS) for key in keys}


@pytest.mark.parametrize("action", ["resolve", "acknowledge"])
def test_undo_bulk_change_restores_each_alert_of_a_group(monkeypatch, request, action):
    client = _auth_client(monkeypatch, request)
    w = _match_world()
    # The branch group: a3 and a5 open, a4 acknowledged by an operator.
    group = {"group_by": "device", "group_key": str(w["branch"])}
    before = _alert_states(w, "a3", "a4", "a5")

    done = client.post(f"/api/monitoring/alerts/{action}-matching", json=group).json()
    changed = 3 if action == "resolve" else 2
    assert done[f"{action}d"] == changed
    # The source sees a3's condition gone in between.
    asyncio.run(db.resolve_monitoring_alerts("match:a3"))
    source_resolved = _alert_states(w, "a3")

    [change] = client.get(_CHANGES_URL).json()["changes"]
    assert (change["id"], change["action"]) == (done["change_id"], action)
    assert (change["alerts"], change["changed_since"], change["skipped"]) == (changed - 1, 1, 0)

    result = client.post(f"{_CHANGES_URL}/{change['id']}/undo").json()
    assert result == {"ok": True, "restored": changed - 1, "skipped": 0, "changed_since": 1}
    assert _alert_states(w, "a4", "a5") == {key: before[key] for key in ("a4", "a5")}
    assert _alert_states(w, "a3") == source_resolved
    assert _alert_rows()[w["a3"]]["state"] == "resolved"
    assert client.get(_CHANGES_URL).json()["changes"] == []


def test_undo_leaves_alerts_raised_again_or_changed_by_another_user(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    w = _match_world()
    done = client.post(_RESOLVE_URL, json={"metric": "cpu"}).json()
    assert done["resolved"] == 3
    # a1's condition is still there: a new alert. Someone else notes nothing on a6
    # but its source clears it.
    asyncio.run(
        db.create_monitoring_alert(
            w["core"], None, "threshold", "cpu", "CPU again", "warning", dedup_key="match:a1", notify=False
        )
    )
    asyncio.run(db.resolve_monitoring_alerts("match:a6"))

    result = client.post(f"{_CHANGES_URL}/{done['change_id']}/undo").json()
    assert (result["restored"], result["changed_since"]) == (1, 2)
    rows = _alert_rows()
    assert rows[w["a4"]]["state"] == "acknowledged" and rows[w["a4"]]["acknowledged_by"] == "night-shift"
    assert rows[w["a1"]]["state"] == rows[w["a6"]]["state"] == "resolved"

    acked = client.post("/api/monitoring/alerts/acknowledge-matching", json={"metric": "memory"}).json()
    asyncio.run(db.acknowledge_monitoring_alert(w["a2"], "day-shift"))
    result = client.post(f"{_CHANGES_URL}/{acked['change_id']}/undo").json()
    assert (result["restored"], result["changed_since"]) == (0, 1)
    assert _alert_rows()[w["a2"]]["acknowledged_by"] == "day-shift"


def test_undo_bulk_change_needs_write_access_to_the_alerts(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _match_world()
    features = ["monitoring", "monitoring.write"]
    east = user_client(admin, "undo-east-writer", features=features, write_groups=[w["east"]])
    reader = user_client(admin, "undo-east-reader", features=features, read_groups=[w["east"]])
    viewer = user_client(admin, "undo-viewer", features=["monitoring"], write_groups=[w["east"]])
    change_id = admin.post(_RESOLVE_URL, json={"metric": "cpu"}).json()["change_id"]
    url = f"{_CHANGES_URL}/{change_id}/undo"

    assert viewer.post(url).status_code == 403
    assert reader.get(_CHANGES_URL).json()["changes"] == []
    assert reader.post(url).status_code == 404
    assert _alert_rows()[w["a1"]]["state"] == "resolved"

    [change] = east.get(_CHANGES_URL).json()["changes"]
    assert (change["alerts"], change["skipped"]) == (2, 1)
    result = east.post(url).json()
    assert (result["restored"], result["skipped"]) == (2, 1)
    rows = _alert_rows()
    assert rows[w["a1"]]["state"] == "open" and rows[w["a6"]]["state"] == "resolved"


def test_undo_bulk_change_is_audited_and_sends_no_overdue_escalation(monkeypatch, request):
    from netcontrol.routes import monitoring

    client = _auth_client(monkeypatch, request)
    w = _match_world()
    change_id = client.post(_RESOLVE_URL, json={"metric": "memory"}).json()["change_id"]
    audits: list[tuple] = []

    async def record(*args, **kwargs):
        audits.append((args, kwargs))

    monkeypatch.setattr(monitoring, "_audit", record)
    assert client.post(f"{_CHANGES_URL}/{change_id}/undo").status_code == 200
    assert audits[0][0] == ("monitoring", "alerts.bulk_change_undone")
    assert audits[0][1]["detail"] == f"change={change_id} action=resolve restored=1 skipped=0 changed_since=0"
    assert _alert_rows()[w["a2"]]["notices_quiet_before"]
    assert client.post(f"{_CHANGES_URL}/{change_id}/undo").status_code == 404


_UTC_MINUTES_AGO = "to_char((NOW() AT TIME ZONE 'UTC') - make_interval(mins => $1), 'YYYY-MM-DD HH24:MI:SS')"


def test_undone_alerts_send_only_the_escalation_notices_due_after_the_undo(monkeypatch, request):
    from netcontrol import escalation_policies
    from netcontrol.routes import monitoring, state

    client = _auth_client(monkeypatch, request)
    w = _match_world()
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_after_minutes", 30)
    # Steps due 30 and 55 minutes after an alert was raised.
    policy_id = asyncio.run(
        db.create_escalation_policy(
            name="Undo",
            description="",
            steps=[
                {"after_minutes": 30, "channel_ids": ["noc-mail"], "rotation_id": None},
                {"after_minutes": 55, "channel_ids": ["lead-page"], "rotation_id": None},
            ],
            repeat_after_minutes=0,
            repeat_count=0,
            is_default=True,
            enabled=True,
            created_by="admin",
        )
    )
    asyncio.run(
        pg_raw.execute(
            f"UPDATE escalation_policies SET created_at = {_UTC_MINUTES_AGO} WHERE id = $2",  # nosec B608
            120,
            policy_id,
        )
    )
    # a1 was raised 60 minutes ago, a6 35 minutes ago.
    for key, age in (("a1", 60), ("a6", 35)):
        asyncio.run(
            pg_raw.execute(
                f"UPDATE monitoring_alerts SET created_at = {_UTC_MINUTES_AGO} WHERE id = $2",  # nosec B608
                age,
                w[key],
            )
        )

    change_id = client.post(_RESOLVE_URL, json={"metric": "cpu"}).json()["change_id"]
    assert client.post(f"{_CHANGES_URL}/{change_id}/undo").json()["restored"] == 3
    assert all(_alert_rows()[w[key]]["notices_quiet_before"] for key in ("a1", "a6"))
    # As if the undo was 20 minutes ago, so a step can have come due since.
    asyncio.run(
        pg_raw.execute(
            f"UPDATE monitoring_alerts SET notices_quiet_before = {_UTC_MINUTES_AGO} "  # nosec B608
            "WHERE notices_quiet_before IS NOT NULL",
            20,
        )
    )
    sent: list[dict] = []

    async def hook(alert: dict) -> None:
        sent.append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", hook)

    # Severity escalation: a1's came due before the undo, a6's after it.
    assert asyncio.run(monitoring._run_alert_escalation()) == 2
    assert [(n["event"], n["alert_id"]) for n in sent] == [("escalated", w["a6"])]
    rows = _alert_rows()
    assert rows[w["a1"]]["severity"] == rows[w["a6"]]["severity"] == "critical"

    # Policy steps: only a1's first came due before the undo.
    sent.clear()
    assert asyncio.run(escalation_policies.run_policy_pass()) == 3
    assert sorted((n["alert_id"], n["step_number"]) for n in sent) == sorted([(w["a1"], 2), (w["a6"], 1)])
    assert {n["event"] for n in sent} == {escalation_policies.POLICY_STEP_EVENT}


def _detail_world() -> dict[str, int]:
    """Groups east and west. edge-linked (east) is linked to a Cato site
    with a stored state, edge-plain (east) has no link, edge-west (west).
    A global rule and a rule on the west group; alerts on each host."""

    async def _seed() -> dict[str, int]:
        w: dict[str, int] = {}
        w["east"] = await db.create_group("detail-east")
        w["west"] = await db.create_group("detail-west")
        w["linked"] = await db.add_host(w["east"], "edge-linked.example.com", "192.0.2.21")
        w["plain"] = await db.add_host(w["east"], "edge-plain.example.com", "192.0.2.22")
        w["westhost"] = await db.add_host(w["west"], "edge-west.example.com", "198.51.100.23")
        await db.set_host_source_link(w["linked"], "cato", 9, "site:41")
        await db.apply_topology_entity_states(
            "cato",
            9,
            [{"entity_type": "device", "entity_id": "site:41", "name": "Branch 41", "state": "up"}],
            org_name="Example account",
        )
        w["rule"] = await db.create_alert_rule("CPU high", "cpu", operator=">=", value=85, severity="critical")
        w["west_rule"] = await db.create_alert_rule("West memory", "memory", value=90, group_id=w["west"])
        w["ruled"] = await db.create_monitoring_alert(
            w["linked"],
            None,
            "threshold",
            "cpu",
            "Rule 'CPU high': cpu = 92.0 >= 85.0",
            "critical",
            value=92.0,
            threshold=85.0,
            rule_id=w["rule"],
            dedup_key="detail:ruled",
            notify=False,
        )
        w["plain_alert"] = await db.create_monitoring_alert(
            w["plain"], None, "status", "host_down", "Host is down", "critical", dedup_key="detail:down", notify=False
        )
        w["west_ruled"] = await db.create_monitoring_alert(
            w["plain"],
            None,
            "threshold",
            "memory",
            "memory high",
            rule_id=w["west_rule"],
            dedup_key="detail:west",
            notify=False,
        )
        w["west_alert"] = await db.create_monitoring_alert(
            w["westhost"], None, "threshold", "cpu", "cpu high", dedup_key="detail:westhost", notify=False
        )
        return w

    return asyncio.run(_seed())


def test_alert_detail_gives_the_alert_its_host_and_its_rule(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    w = _detail_world()

    resp = client.get(f"/api/monitoring/alerts/{w['ruled']}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["alert"]["id"] == w["ruled"] and body["alert"]["hostname"] == "edge-linked.example.com"
    assert body["alert"]["value"] == 92.0 and body["alert"]["threshold"] == 85.0
    assert body["rule"] == {
        "id": w["rule"],
        "name": "CPU high",
        "metric": "cpu",
        "operator": ">=",
        "value": 85.0,
        "severity": "critical",
        "rule_type": "threshold",
        "critical_value": None,
        "reset_value": None,
        "duration_minutes": 0,
        "conditions": None,
    }
    host = body["host"]
    assert host["host_id"] == w["linked"] and host["ip_address"] == "192.0.2.21"
    assert host["group_id"] == w["east"] and host["group_name"] == "detail-east"
    # A full-mode host keeps its source link: shown whatever the mode.
    assert host["monitoring_mode"] is None and host["effective_monitoring_mode"] == "full"
    assert host["monitoring_mode_source"] == "group" and host["monitored_by"] == "poll"
    assert host["source_linked"] is True and host["poller"] is None
    source = host["source"]
    assert source["provider"] == "cato" and source["org_name"] == "Example account"
    assert source["device_id"] == "site:41" and source["name"] == "Branch 41" and source["state"] == "up"

    # A host with no link, an alert with no rule.
    body = client.get(f"/api/monitoring/alerts/{w['plain_alert']}").json()
    assert body["rule"] is None and body["alert"]["metric"] == "host_down"
    assert body["host"]["source_linked"] is False and body["host"]["source"] is None

    # A deleted rule clears the alert's rule_id: no rule.
    asyncio.run(db.delete_alert_rule(w["rule"]))
    assert client.get(f"/api/monitoring/alerts/{w['ruled']}").json()["rule"] is None


def test_alert_detail_survives_a_failed_source_state_read(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    w = _detail_world()

    async def boom(_keys):
        raise RuntimeError("entity store offline")

    monkeypatch.setattr(monitored_hosts, "entity_states", boom)
    resp = client.get(f"/api/monitoring/alerts/{w['ruled']}")
    assert resp.status_code == 200, resp.text
    host = resp.json()["host"]
    assert host["source_linked"] is True and host["source"] is None


def test_alert_detail_of_an_unknown_alert_is_404(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.get("/api/monitoring/alerts/987654")
    assert resp.status_code == 404
    assert "Alert not found" in resp.text
    assert client.get("/api/monitoring/alerts/not-a-number").status_code == 422


def test_alert_detail_follows_object_scope(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _detail_world()
    scoped = user_client(admin, "detail-east-reader", features=["monitoring"], read_groups=[w["east"]])

    # A host outside the caller's groups: the same 404 as an unknown alert.
    hidden = scoped.get(f"/api/monitoring/alerts/{w['west_alert']}")
    unknown = scoped.get("/api/monitoring/alerts/987654")
    assert hidden.status_code == unknown.status_code == 404
    assert hidden.json() == unknown.json()

    # Its own host: shown; a rule on a group it cannot read is left out.
    resp = scoped.get(f"/api/monitoring/alerts/{w['west_ruled']}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["alert"]["rule_id"] == w["west_rule"] and resp.json()["rule"] is None
    assert admin.get(f"/api/monitoring/alerts/{w['west_ruled']}").json()["rule"]["name"] == "West memory"
    # A global rule is read by everyone.
    assert scoped.get(f"/api/monitoring/alerts/{w['ruled']}").json()["rule"]["name"] == "CPU high"


# ── One fleet poll at a time ─────────────────────────────────────────────────

_POLL_ENDPOINTS = (
    "/api/monitoring/poll-now",
    "/api/monitoring/poll-now/stream",
    "/api/admin/monitoring/run-now",
)


def _fresh_fleet_lock(monkeypatch) -> asyncio.Lock:
    from netcontrol.routes import monitoring

    lock = asyncio.Lock()
    monkeypatch.setattr(monitoring, "_FLEET_POLL_LOCK", lock)
    return lock


def test_manual_poll_while_a_sweep_runs_answers_409(monkeypatch, request):
    from netcontrol.routes import monitoring

    client = _auth_client(monkeypatch, request)
    lock = _fresh_fleet_lock(monkeypatch)
    calls: list[bool] = []

    async def fake_once(*, force=False, host_ids=None):
        calls.append(force)
        return {"enabled": True, "hosts_polled": 0, "alerts_created": 0, "errors": 0}

    monkeypatch.setattr(monitoring, "_run_monitoring_poll_once", fake_once)
    # A sweep is running (taking a free lock never waits, so this binds no loop).
    asyncio.run(lock.acquire())
    for url in _POLL_ENDPOINTS:
        resp = client.post(url)
        assert resp.status_code == 409, url
        assert resp.json()["error"]["message"] == monitoring.FLEET_POLL_RUNNING, url
    assert calls == []

    lock.release()
    for url in ("/api/monitoring/poll-now", "/api/admin/monitoring/run-now"):
        assert client.post(url).status_code == 200, url
        assert not lock.locked(), url
    assert calls == [True, True]


def test_one_device_poll_checks_write_and_object_access(monkeypatch, request):
    from netcontrol.routes import monitoring

    admin = _auth_client(monkeypatch, request)
    w = _alert_marks_world()
    elsewhere = asyncio.run(db.create_group("poll-elsewhere"))
    lock = _fresh_fleet_lock(monkeypatch)
    calls: list[tuple[bool, frozenset | None]] = []

    async def fake_once(*, force=False, host_ids=None):
        calls.append((force, host_ids))
        return {"enabled": True, "hosts_polled": 1, "alerts_created": 2, "errors": 0}

    monkeypatch.setattr(monitoring, "_run_monitoring_poll_once", fake_once)
    url = f"/api/monitoring/hosts/{w['one']}/poll-now"

    # Read-only on its group, no monitoring write, another group, an unknown host.
    read_only = user_client(admin, "poll-reader", features=["monitoring", "monitoring.write"], read_groups=[w["group"]])
    assert read_only.post(url).status_code == 403
    no_write = user_client(admin, "poll-nowrite", features=["monitoring"], write_groups=[w["group"]])
    assert no_write.post(url).status_code == 403
    other = user_client(admin, "poll-other", features=["monitoring", "monitoring.write"], write_groups=[elsewhere])
    assert other.post(url).status_code == 404
    assert admin.post("/api/monitoring/hosts/999999/poll-now").status_code == 404
    assert calls == []

    # A writer of the group polls that one device, even while a fleet sweep runs.
    writer = user_client(admin, "poll-writer", features=["monitoring", "monitoring.write"], write_groups=[w["group"]])
    asyncio.run(lock.acquire())
    resp = writer.post(url)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["host_id"] == w["one"] and body["hosts_polled"] == 1 and body["message"] == ""
    assert calls == [(True, frozenset({w["one"]}))]
    assert lock.locked()


def test_one_device_poll_says_why_it_was_not_polled(monkeypatch, request):
    from netcontrol.routes import monitoring

    admin = _auth_client(monkeypatch, request)
    w = _alert_marks_world()

    async def fake_once(*, force=False, host_ids=None):
        return {
            "enabled": True,
            "hosts_polled": 0,
            "alerts_created": 0,
            "errors": 0,
            "remote_message": "Polled by Remote A.",
        }

    monkeypatch.setattr(monitoring, "_run_monitoring_poll_once", fake_once)
    resp = admin.post(f"/api/monitoring/hosts/{w['one']}/poll-now")
    assert resp.status_code == 200, resp.text
    assert resp.json()["message"] == "Polled by Remote A."


def test_one_device_poll_failure_and_plain_fallback_messages(monkeypatch, request):
    from netcontrol.routes import monitoring

    admin = _auth_client(monkeypatch, request)
    w = _alert_marks_world()
    answers = [
        {"enabled": True, "hosts_polled": 0, "alerts_created": 0, "errors": 1},
        {"enabled": True, "hosts_polled": 0, "alerts_created": 0, "errors": 0},
    ]

    async def fake_once(*, force=False, host_ids=None):
        return answers.pop(0)

    monkeypatch.setattr(monitoring, "_run_monitoring_poll_once", fake_once)
    url = f"/api/monitoring/hosts/{w['one']}/poll-now"
    failed = admin.post(url).json()["message"]
    assert "failed or timed out" in failed and "no SNMP" not in failed
    assert "application log" in failed and "Poll history" not in failed
    assert "no SNMP or ping monitoring" in admin.post(url).json()["message"]


def test_fleet_poll_lock_is_released_when_the_poll_fails(monkeypatch, request):
    from netcontrol.routes import monitoring

    client = _auth_client(monkeypatch, request)
    lock = _fresh_fleet_lock(monkeypatch)

    async def boom(*, force=False, host_ids=None):
        raise RuntimeError("poll failed")

    monkeypatch.setattr(monitoring, "_run_monitoring_poll_once", boom)
    assert client.post("/api/monitoring/poll-now").status_code == 500
    assert not lock.locked()


async def test_a_second_manual_poll_does_not_run_while_one_holds_the_lock(monkeypatch):
    from netcontrol.routes import monitoring

    lock = asyncio.Lock()
    monkeypatch.setattr(monitoring, "_FLEET_POLL_LOCK", lock)
    calls: list[bool] = []

    async def fake_once(*, force=False, host_ids=None):
        calls.append(force)
        return {"enabled": True}

    monkeypatch.setattr(monitoring, "_run_monitoring_poll_once", fake_once)
    async with lock:
        assert await monitoring._run_fleet_poll() is None
    assert calls == []
    assert await monitoring._run_fleet_poll() == {"enabled": True}
    assert not lock.locked()


async def test_poll_stream_holds_the_lock_until_the_client_goes(monkeypatch):
    from netcontrol.routes import monitoring

    lock = asyncio.Lock()
    monkeypatch.setattr(monitoring, "_FLEET_POLL_LOCK", lock)
    host = {"id": 1, "hostname": "edge-sw1", "ip_address": "192.0.2.10"}
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def targets():
        return [(host, None, {})]

    async def hang(h, cred, snmp_cfg):
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def no_hosts(request, *, write=False):
        return None

    async def empty(*args, **kwargs):
        return []

    monkeypatch.setattr(monitoring, "_build_poll_targets", targets)
    monkeypatch.setattr(monitoring, "_poll_host_monitoring", hang)
    monkeypatch.setattr(monitoring, "readable_host_ids", no_hosts)
    monkeypatch.setattr(monitoring, "_get_session", lambda request: None)
    monkeypatch.setattr(monitoring.db, "get_alert_rules", empty)
    monkeypatch.setattr(monitoring.db, "get_active_alert_suppressions", empty)

    response = await monitoring.monitoring_poll_now_stream(object())
    events = response.body_iterator
    assert '"type": "start"' in await events.__anext__()
    # The next event waits on the hung poll.
    pending = asyncio.ensure_future(events.__anext__())
    await asyncio.wait_for(started.wait(), timeout=5)
    assert lock.locked()

    # A second stream while this one runs is refused before it starts.
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as refused:
        await monitoring.monitoring_poll_now_stream(object())
    assert refused.value.status_code == 409

    # The client goes away (the server cancels the body): the sweep's polls
    # are cancelled and the lock freed.
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    await events.aclose()
    assert not lock.locked()
    await asyncio.wait_for(cancelled.wait(), timeout=5)

    # A disconnect between two events (GeneratorExit at a yield) frees it too.
    events = (await monitoring.monitoring_poll_now_stream(object())).body_iterator
    assert '"type": "start"' in await events.__anext__()
    assert lock.locked()
    await events.aclose()
    assert not lock.locked()


async def test_poll_stream_started_after_another_reports_an_error_event(monkeypatch):
    from netcontrol.routes import monitoring

    lock = asyncio.Lock()
    monkeypatch.setattr(monitoring, "_FLEET_POLL_LOCK", lock)

    async def no_hosts(request, *, write=False):
        return None

    monkeypatch.setattr(monitoring, "readable_host_ids", no_hosts)
    monkeypatch.setattr(monitoring, "_get_session", lambda request: None)
    # The handler's check passes; another sweep starts before the body runs.
    response = await monitoring.monitoring_poll_now_stream(object())
    async with lock:
        chunks = [chunk async for chunk in response.body_iterator]
    assert len(chunks) == 1
    assert '"type": "error"' in chunks[0] and monitoring.FLEET_POLL_RUNNING in chunks[0]


# ── One poll of a device at a time, whichever sweep reaches it ───────────────

_POLLED_HOST = {"id": 7, "hostname": "edge-sw1", "ip_address": "192.0.2.10"}


def _sweep_fakes(monkeypatch, poll) -> dict[str, list]:
    """A one-host fleet polled by ``poll``; what the sweep stored and recorded."""
    from netcontrol.routes import monitoring

    seen: dict[str, list] = {"stored": [], "backoff": []}

    async def targets():
        return [(_POLLED_HOST, None, {})]

    async def store(h, res, rules, suppressions=None):
        seen["stored"].append(h["id"])
        return 2

    async def empty(*args, **kwargs):
        return []

    async def nothing(*args, **kwargs):
        return None

    async def claim_all(gaps, now, *, force=False):
        # A fleet of hosts not in the database: this server claims them all.
        return set(gaps)

    monkeypatch.setattr(monitoring, "_HOST_POLLS_RUNNING", {})
    monkeypatch.setattr(monitoring.db, "claim_poll_hosts", claim_all)
    monkeypatch.setattr(monitoring, "_build_poll_targets", targets)
    monkeypatch.setattr(monitoring, "_poll_host_monitoring", poll)
    monkeypatch.setattr(monitoring, "_process_poll_result", store)
    monkeypatch.setattr(monitoring, "_poll_backoff_record", lambda host_id, ok: seen["backoff"].append((host_id, ok)))
    monkeypatch.setattr(monitoring, "_poll_backoff_should_skip", lambda host_id: False)
    monkeypatch.setattr(monitoring, "_audit", nothing)
    monkeypatch.setattr(monitoring.db, "get_alert_rules", empty)
    monkeypatch.setattr(monitoring.db, "get_active_alert_suppressions", empty)
    monkeypatch.setitem(monitoring.state.MONITORING_CONFIG, "enabled", True)
    return seen


async def test_a_device_is_polled_once_when_two_sweeps_reach_it(monkeypatch):
    """The scheduled cycle does not take the manual poll lock, so two sweeps
    can overlap: the second to reach a device waits for the first one's poll
    and opens no session of its own."""
    from netcontrol.routes import monitoring

    started = asyncio.Event()
    release = asyncio.Event()
    polls: list[int] = []

    async def slow_poll(h, cred, snmp_cfg):
        polls.append(h["id"])
        started.set()
        await release.wait()
        return {"poll_status": "ok"}

    _sweep_fakes(monkeypatch, slow_poll)
    sem = asyncio.Semaphore(4)
    first = asyncio.create_task(monitoring._poll_target(_POLLED_HOST, None, {}, sem, 30))
    await asyncio.wait_for(started.wait(), timeout=5)
    second = asyncio.create_task(monitoring._poll_target(_POLLED_HOST, None, {}, sem, 30))
    await asyncio.sleep(0)  # the second runs up to its wait on the first one's poll
    release.set()
    assert await first == (_POLLED_HOST, {"poll_status": "ok"}, None, False)
    assert await second == (_POLLED_HOST, {"poll_status": "ok"}, None, True)
    assert polls == [7]
    assert monitoring._HOST_POLLS_RUNNING == {}

    # A poll that is cancelled has no outcome to share: the waiting sweep
    # polls the device itself.
    started.clear()
    release.clear()
    first = asyncio.create_task(monitoring._poll_target(_POLLED_HOST, None, {}, sem, 30))
    await asyncio.wait_for(started.wait(), timeout=5)
    second = asyncio.create_task(monitoring._poll_target(_POLLED_HOST, None, {}, sem, 30))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    assert await second == (_POLLED_HOST, {"poll_status": "ok"}, None, False)
    assert polls == [7, 7, 7]
    assert monitoring._HOST_POLLS_RUNNING == {}


async def test_poll_target_reports_a_timeout_and_a_failure(monkeypatch):
    from netcontrol.routes import monitoring

    async def hang(h, cred, snmp_cfg):
        await asyncio.sleep(3600)

    _sweep_fakes(monkeypatch, hang)
    host, result, error, joined = await monitoring._poll_target(_POLLED_HOST, None, {}, asyncio.Semaphore(1), 0.01)
    assert (host, result, joined) == (_POLLED_HOST, None, False)
    assert isinstance(error, TimeoutError) and str(error) == "poll exceeded 0s"

    async def boom(h, cred, snmp_cfg):
        raise RuntimeError("no route to host")

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", boom)
    _, result, error, joined = await monitoring._poll_target(_POLLED_HOST, None, {}, asyncio.Semaphore(1), 30)
    assert result is None and joined is False and str(error) == "no route to host"
    assert monitoring._HOST_POLLS_RUNNING == {}


async def test_a_sweep_does_not_store_a_reading_another_sweep_took(monkeypatch):
    """Both kinds of sweep count a device another sweep is polling, and
    leave storing its result, its alerts and its backoff to that sweep."""
    from netcontrol.routes import monitoring

    polls: list[int] = []

    async def poll(h, cred, snmp_cfg):
        polls.append(h["id"])
        return {"poll_status": "ok"}

    seen = _sweep_fakes(monkeypatch, poll)

    async def no_hosts(request, *, write=False):
        return None

    monkeypatch.setattr(monitoring, "readable_host_ids", no_hosts)
    monkeypatch.setattr(monitoring, "_get_session", lambda request: None)
    monkeypatch.setattr(monitoring, "_FLEET_POLL_LOCK", asyncio.Lock())

    def other_sweep_outcome(outcome) -> None:
        running = asyncio.get_running_loop().create_future()
        running.set_result(outcome)
        monitoring._HOST_POLLS_RUNNING[7] = running

    other_sweep_outcome(({"poll_status": "ok", "cpu_percent": 12}, None))
    result = await monitoring._run_monitoring_poll_once(force=True)
    assert (result["hosts_polled"], result["alerts_created"], result["errors"]) == (1, 0, 0)
    chunks = [chunk async for chunk in (await monitoring.monitoring_poll_now_stream(object())).body_iterator]
    done = next(chunk for chunk in chunks if '"type": "host_done"' in chunk)
    assert '"cpu": 12' in done and '"alerts": 0' in done

    other_sweep_outcome((None, RuntimeError("no route to host")))
    result = await monitoring._run_monitoring_poll_once(force=True)
    assert (result["hosts_polled"], result["errors"]) == (0, 1)
    chunks = [chunk async for chunk in (await monitoring.monitoring_poll_now_stream(object())).body_iterator]
    assert any('"type": "host_error"' in chunk for chunk in chunks)

    assert polls == [] and seen == {"stored": [], "backoff": []}

    # With no other sweep on the device, the sweep polls and stores it.
    del monitoring._HOST_POLLS_RUNNING[7]
    result = await monitoring._run_monitoring_poll_once(force=True)
    assert (result["hosts_polled"], result["alerts_created"]) == (1, 2)
    assert polls == [7] and seen == {"stored": [7], "backoff": [(7, True)]}


# ── Alert marks of one device ────────────────────────────────────────────────


def _alert_marks_world() -> dict[str, int]:
    """Two hosts. Host one: an alert raised inside the window and cleared
    after it, one raised before and cleared inside it, one wholly before, one
    wholly after. Host two: an alert inside the window, plus 600 newer ones."""

    async def _seed() -> dict[str, int]:
        conn = await pg_raw.connect()
        try:
            group = await conn.fetchval("INSERT INTO inventory_groups (name) VALUES ('marks') RETURNING id")
            w = {"group": group}
            for key, name, ip in (("one", "marks-one", "192.0.2.31"), ("two", "marks-two", "192.0.2.32")):
                w[key] = await conn.fetchval(
                    "INSERT INTO hosts (group_id, hostname, ip_address) VALUES ($1, $2, $3) RETURNING id",
                    group,
                    name,
                    ip,
                )

            async def alert(host: int, metric: str, created: str, cleared: str | None, n: int = 0) -> None:
                await conn.execute(
                    """INSERT INTO monitoring_alerts (host_id, alert_type, metric, message, severity, dedup_key,
                                                      created_at, cleared_at)
                       VALUES ($1, 'threshold', $2, $2 || ' high', 'warning', $3, $4, $5)""",
                    host,
                    metric,
                    f"{host}:{metric}:{n}",
                    created,
                    cleared,
                )

            await alert(w["one"], "inside", "2026-01-02 10:00:00", "2026-01-03 09:00:00")
            await alert(w["one"], "clears_inside", "2026-01-01 23:00:00", "2026-01-02 11:00:00")
            await alert(w["one"], "before", "2026-01-01 01:00:00", "2026-01-01 02:00:00")
            await alert(w["one"], "after", "2026-01-02 13:00:00", None)
            await alert(w["one"], "at_edge", "2026-01-02 12:00:00", None)
            await alert(w["two"], "other_host", "2026-01-02 10:30:00", None)
            for i in range(600):
                await alert(w["two"], f"busy{i}", "2026-01-02 11:30:00", None, i)
            return w
        finally:
            await conn.close()

    return asyncio.run(_seed())


def test_host_alert_marks_return_only_that_hosts_alerts_in_the_window(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    w = _alert_marks_world()
    window = {"start": "2026-01-02T00:00:00Z", "end": "2026-01-02T12:00:00Z"}

    resp = client.get(f"/api/monitoring/hosts/{w['one']}/alert-marks", params=window)
    assert resp.status_code == 200, resp.text
    metrics = sorted(a["metric"] for a in resp.json()["alerts"])
    # Raised in the window, cleared in it, and on the end edge; never before, after, or host two's.
    assert metrics == ["at_edge", "clears_inside", "inside"]

    other = client.get(f"/api/monitoring/hosts/{w['two']}/alert-marks", params=window).json()["alerts"]
    assert len(other) == 500 and "inside" not in {a["metric"] for a in other}

    assert (
        client.get(f"/api/monitoring/hosts/{w['one']}/alert-marks", params={**window, "start": "soon"}).status_code
        == 400
    )
    assert client.get("/api/monitoring/hosts/987654/alert-marks", params=window).json() == {"alerts": []}


def test_host_alert_marks_follow_object_scope(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _alert_marks_world()
    elsewhere = asyncio.run(db.create_group("marks-elsewhere"))
    scoped = user_client(admin, "marks-reader", features=["monitoring"], read_groups=[elsewhere])
    resp = scoped.get(
        f"/api/monitoring/hosts/{w['one']}/alert-marks",
        params={"start": "2026-01-02T00:00:00Z", "end": "2026-01-02T12:00:00Z"},
    )
    assert resp.status_code == 404


def test_device_neighbors_list_both_ends_and_omit_unreadable_ones(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _alert_marks_world()

    async def _seed() -> dict[str, int]:
        hidden_group = await db.create_group("neighbors-hidden")
        conn = await pg_raw.connect()
        try:
            hidden = await conn.fetchval(
                "INSERT INTO hosts (group_id, hostname, ip_address) VALUES ($1, 'hidden-sw', '192.0.2.77') RETURNING id",
                hidden_group,
            )
        finally:
            await conn.close()
        # one -> two (resolved), one -> hidden (other group), one -> phone (not in inventory),
        # hidden -> one (seen from the other side), two lists one back.
        await db.upsert_topology_link(
            w["one"], "192.0.2.31", "Gi0/1", w["two"], "192.0.2.32", "marks-two", "Gi0/2", "cdp"
        )
        await db.upsert_topology_link(
            w["one"], "192.0.2.31", "Gi0/3", hidden, "192.0.2.77", "hidden-sw", "Gi0/9", "cdp"
        )
        await db.upsert_topology_link(w["one"], "192.0.2.31", "Gi0/4", None, "192.0.2.90", "phone-1", "eth0", "lldp")
        await db.upsert_topology_link(
            hidden, "192.0.2.77", "Gi0/8", w["one"], "192.0.2.31", "marks-one", "Gi0/5", "cdp"
        )
        await db.upsert_topology_link(
            w["two"], "192.0.2.32", "Gi0/2", w["one"], "192.0.2.31", "marks-one", "Gi0/1", "cdp"
        )
        # never resolved to a host, but it is the hidden device (by name / by address)
        await db.upsert_topology_link(
            w["one"], "192.0.2.31", "Gi0/6", None, "192.0.2.150", "Hidden-SW", "Gi0/7", "cdp"
        )
        await db.upsert_topology_link(w["one"], "192.0.2.31", "Gi0/10", None, "192.0.2.77", "other-name", "e1", "lldp")
        # the hidden device again, announcing its name with a domain
        await db.upsert_topology_link(
            w["one"], "192.0.2.31", "Gi0/11", None, "192.0.2.151", "Hidden-SW.example.com", "Gi0/12", "lldp"
        )
        return {"hidden": hidden}

    ids = asyncio.run(_seed())
    url = f"/api/monitoring/hosts/{w['one']}/neighbors"

    rows = admin.get(url).json()["neighbors"]
    by_name = {r["neighbor_name"]: r for r in rows}
    assert set(by_name) == {"marks-two", "hidden-sw", "phone-1", "Hidden-SW", "other-name", "Hidden-SW.example.com"}
    assert by_name["marks-two"]["neighbor_host_id"] == w["two"]
    assert by_name["marks-two"]["local_interface"] == "Gi0/1" and by_name["marks-two"]["neighbor_interface"] == "Gi0/2"
    assert by_name["phone-1"]["neighbor_host_id"] is None
    assert len(rows) == 7

    reader = user_client(admin, "neighbors-reader", features=["monitoring"], read_groups=[w["group"]])
    scoped_rows = reader.get(url).json()["neighbors"]
    assert {r["neighbor_name"] for r in scoped_rows} == {"marks-two", "phone-1"}
    assert ids["hidden"] not in {r["neighbor_host_id"] for r in scoped_rows}
    assert "192.0.2.77" not in reader.get(url).text
    assert "idden-" not in reader.get(url).text and "other-name" not in reader.get(url).text

    other = user_client(
        admin, "neighbors-other", features=["monitoring"], read_groups=[asyncio.run(db.create_group("nb-else"))]
    )
    assert other.get(url).status_code == 404
    assert admin.get("/api/monitoring/hosts/999999/neighbors").status_code == 404


# ── Monitoring mode of many devices ──────────────────────────────────────────


def _fleet_beyond_one_page(count: int = 205) -> dict:
    """Groups east (``count`` hosts, past one page of the Devices list) and west (two)."""

    async def _seed() -> dict:
        east = await db.create_group("mode-east")
        west = await db.create_group("mode-west")
        return {
            "east": east,
            "west": west,
            "easthosts": [
                await db.add_host(east, f"bulk-{n:03d}.example.com", f"192.0.2.{n + 1}") for n in range(count)
            ],
            "westhosts": [
                await db.add_host(west, f"bulk-w{n}.example.com", f"198.51.100.{n + 1}") for n in range(2)
            ],
        }

    return asyncio.run(_seed())


def _host_modes() -> dict[int, str | None]:
    return {int(r["id"]): r["monitoring_mode"] for r in asyncio.run(pg_raw.fetch("SELECT * FROM hosts"))}


def test_all_matching_devices_reaches_past_one_page_and_skips_what_the_user_may_not_change(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _fleet_beyond_one_page()
    scoped = user_client(
        admin,
        "mode-east-writer",
        features=["monitoring", "inventory", "inventory.write"],
        read_groups=[w["east"], w["west"]],
        write_groups=[w["east"]],
    )
    page = scoped.get("/api/monitoring/polls?all_hosts=true&with_total=true&q=bulk-&limit=200").json()
    assert (len(page["polls"]), page["total"]) == (200, 207)
    ids = scoped.get("/api/monitoring/polls/host-ids?q=bulk-").json()["host_ids"]
    assert sorted(ids) == sorted(w["easthosts"] + w["westhosts"])
    assert scoped.get("/api/monitoring/polls/host-ids?q=bulk-w").json()["host_ids"] == w["westhosts"]

    body = {"host_ids": ids, "monitoring_mode": "off", "skip_denied": True}
    preview = scoped.post("/api/hosts/monitoring-mode", json={**body, "preview": True}).json()
    assert (sorted(preview["host_ids"]), preview["skipped"]) == (sorted(w["easthosts"]), 2)
    assert set(_host_modes().values()) == {None}
    # Without skip_denied the request is still refused whole.
    assert scoped.post("/api/hosts/monitoring-mode", json={**body, "skip_denied": False}).status_code == 403
    assert scoped.post("/api/hosts/monitoring-mode", json={**body, "skip_denied": False, "preview": True}).status_code == 400

    done = scoped.post("/api/hosts/monitoring-mode", json=body).json()
    assert (done["updated"], done["skipped"]) == (205, 2)
    modes = _host_modes()
    assert {modes[h] for h in w["easthosts"]} == {"off"}
    assert {modes[h] for h in w["westhosts"]} == {None}
    # The list's "Monitored by: Off" filter now matches them, and only them.
    off = scoped.get("/api/monitoring/polls/host-ids?monitored_by=off").json()["host_ids"]
    assert sorted(off) == sorted(w["easthosts"])


def test_undoing_a_bulk_mode_change_gives_every_device_the_mode_it_had(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _fleet_beyond_one_page(count=4)
    full, ping, inherit, off = w["easthosts"]

    def _set(client, ids, mode):
        body = {"host_ids": ids, "monitoring_mode": mode, "skip_denied": True}
        response = client.post("/api/hosts/monitoring-mode", json=body)
        assert response.status_code == 200
        return response.json()

    for host, mode in ((full, "full"), (ping, "ping"), (off, "off")):
        _set(admin, [host], mode)
    before = _host_modes()
    assert [before[h] for h in (full, ping, inherit, off)] == ["full", "ping", None, "off"]

    change = _set(admin, w["easthosts"] + w["westhosts"], "off")["change_id"]
    url = f"/api/hosts/monitoring-mode/changes/{change}/undo"

    # A user who may not write the west group leaves it alone and is told how many.
    scoped = user_client(
        admin,
        "undo-east-writer",
        features=["monitoring", "inventory", "inventory.write"],
        read_groups=[w["east"], w["west"]],
        write_groups=[w["east"]],
    )
    listed = scoped.get("/api/hosts/monitoring-mode/changes").json()["changes"][0]
    assert (listed["id"], listed["devices"], listed["skipped"], listed["changed_since"]) == (change, 3, 2, 0)
    done = scoped.post(url).json()
    assert (done["restored"], done["skipped"], done["changed_since"]) == (3, 2, 0)
    modes = _host_modes()
    assert {h: modes[h] for h in w["easthosts"]} == {h: before[h] for h in w["easthosts"]}
    assert {modes[h] for h in w["westhosts"]} == {"off"}

    # A mode chosen since is kept; the rest goes back.
    chosen, *rest = w["westhosts"]
    _set(admin, [chosen], "ping")
    done = admin.post(url).json()
    assert (done["restored"], done["changed_since"]) == (1, 1)
    modes = _host_modes()
    assert modes[chosen] == "ping"
    assert {h: modes[h] for h in rest} == {h: before[h] for h in rest}

    # Undoing the later change brings the earlier one back into reach.
    later = admin.get("/api/hosts/monitoring-mode/changes").json()["changes"][0]["id"]
    admin.post(f"/api/hosts/monitoring-mode/changes/{later}/undo")
    assert admin.post(url).json()["restored"] == 1
    assert _host_modes() == before
    assert admin.post(url).status_code == 404


def test_the_matching_host_ids_stay_inside_the_readable_groups(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _fleet_beyond_one_page(count=2)
    reader = user_client(admin, "mode-west-reader", features=["monitoring"], read_groups=[w["west"]])
    assert reader.get("/api/monitoring/polls/host-ids").json()["host_ids"] == w["westhosts"]
    assert reader.get("/api/monitoring/polls/host-ids?problems=true").json()["host_ids"] == []
    # Changing the mode takes inventory write.
    body = {"host_ids": w["westhosts"], "monitoring_mode": "off", "skip_denied": True}
    assert reader.post("/api/hosts/monitoring-mode", json=body).status_code == 403


def test_setting_devices_to_off_closes_their_poll_alerts_without_a_recovery_notice(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _fleet_beyond_one_page(count=2)
    host, other = w["easthosts"]

    async def _seed() -> dict[str, int]:
        async def _alert(host_id: int, name: str, alert_type: str, metric: str = "") -> int:
            return await db.create_monitoring_alert(
                host_id=host_id,
                poll_id=None,
                alert_type=alert_type,
                metric=metric or name,
                message=name,
                severity="warning",
                dedup_key=f"{host_id}:{name}",
                hold_acknowledged=True,
            )

        made = {
            "cpu": await _alert(host, "cpu", "threshold"),
            "down": await _alert(host, "host_down", "status"),
            "held": await _alert(host, "memory", "threshold"),
            "syslog": await _alert(host, "power", "syslog"),
            "vendor": await _alert(host, "meraki wireless", "status"),
            "other": await _alert(other, "cpu", "threshold"),
        }
        await db.acknowledge_monitoring_alert(made["held"], "noc-op")
        return made

    alerts = asyncio.run(_seed())
    notices: list[dict] = []

    async def _notice(event: dict) -> None:
        notices.append(event)

    monkeypatch.setattr("routes.db.monitoring._alert_resolved_hook", _notice)

    # A mode that keeps the device polled closes nothing.
    ping = admin.post("/api/hosts/monitoring-mode", json={"host_ids": [host], "monitoring_mode": "ping"}).json()
    assert isinstance(ping.pop("change_id"), int)
    assert ping == {"ok": True, "updated": 1, "skipped": 0, "alerts_closed": 0}

    off = admin.post("/api/hosts/monitoring-mode", json={"host_ids": [host], "monitoring_mode": "off"}).json()
    assert off["alerts_closed"] == 3
    rows = _alert_rows()
    for name in ("cpu", "down", "held"):
        row = rows[alerts[name]]
        assert (row["state"], row["resolved_by"]) == ("resolved", "auto-resolved (monitoring off)")
        assert row["cleared_at"]
    assert rows[alerts["held"]]["acknowledged_by"] == "noc-op"
    for name in ("syslog", "vendor", "other"):
        assert rows[alerts[name]]["state"] == "open"
    assert notices == []


def test_setting_a_group_to_off_closes_the_alerts_of_the_hosts_that_inherit_it(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _fleet_beyond_one_page(count=2)
    inherits, own_full = w["easthosts"]

    async def _seed() -> dict[str, int]:
        await db.set_hosts_monitoring_mode([own_full], "full")
        return {
            f"{host_id}:{name}": await db.create_monitoring_alert(
                host_id=host_id,
                poll_id=None,
                alert_type=alert_type,
                metric=name,
                message=name,
                severity="warning",
                dedup_key=f"{host_id}:{name}",
            )
            for host_id in (inherits, own_full)
            for name, alert_type in (("cpu", "threshold"), ("host_down", "status"))
        }

    alerts = asyncio.run(_seed())
    notices: list[dict] = []

    async def _notice(event: dict) -> None:
        notices.append(event)

    monkeypatch.setattr("routes.db.monitoring._alert_resolved_hook", _notice)

    assert admin.put(f"/api/inventory/{w['east']}", json={"name": "mode-east", "monitoring_mode": "off"}).status_code == 200
    rows = _alert_rows()
    for name in ("cpu", "host_down"):
        row = rows[alerts[f"{inherits}:{name}"]]
        assert (row["state"], row["resolved_by"]) == ("resolved", "auto-resolved (monitoring off)")
        assert rows[alerts[f"{own_full}:{name}"]]["state"] == "open"
    assert notices == []


def test_inheriting_an_off_group_closes_the_alerts_and_both_happen_or_neither(monkeypatch, request):
    admin = _auth_client(monkeypatch, request)
    w = _fleet_beyond_one_page(count=1)
    host = w["easthosts"][0]

    async def _seed() -> int:
        await db.set_hosts_monitoring_mode([host], "full")
        await db.set_group_monitoring_mode(w["east"], "off")
        return await db.create_monitoring_alert(
            host_id=host, poll_id=None, alert_type="threshold", metric="cpu", message="cpu", severity="warning"
        )

    alert = asyncio.run(_seed())
    # A failure while closing leaves the mode as it was (one transaction).
    with monkeypatch.context() as broken:
        broken.setattr("routes.db.monitoring_modes.MONITORING_OFF_RESOLVED_BY", object())
        with pytest.raises(Exception):  # noqa: B017, PT011 - the driver's own error type
            asyncio.run(db.set_hosts_monitoring_mode([host], None))
    assert _host_modes()[host] == "full"
    assert _alert_rows()[alert]["state"] == "open"

    done = admin.post("/api/hosts/monitoring-mode", json={"host_ids": [host], "monitoring_mode": None}).json()
    assert done["alerts_closed"] == 1
    assert _host_modes()[host] is None
    assert _alert_rows()[alert]["state"] == "resolved"
