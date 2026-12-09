"""HTTP-level tests for the monitoring routes.

Covers:
  * alert rules CRUD + validation (name/metric required, operator allowlist)
  * alert suppressions CRUD + active_only filtering
  * alert acknowledge / bulk-acknowledge
  * auth gate on the router

Complements tests/test_monitoring.py, which exercises the poll-cycle logic
directly; this file goes through the FastAPI app with a real session.
"""

from __future__ import annotations

import asyncio

import netcontrol.app as app_module
import pytest

import pg_raw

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


def test_bulk_acknowledge_requires_ids(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.post("/api/monitoring/alerts/bulk-acknowledge", json={"alert_ids": []})
    assert resp.status_code == 400


def test_monitoring_summary_shape(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    resp = client.get("/api/monitoring/summary")
    assert resp.status_code == 200
    assert isinstance(resp.json(), dict)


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

    monkeypatch.setattr(monitoring, "_HOST_POLLS_RUNNING", {})
    monkeypatch.setattr(monitoring, "_build_poll_targets", targets)
    monkeypatch.setattr(monitoring, "_poll_host_monitoring", poll)
    monkeypatch.setattr(monitoring, "_process_poll_result", store)
    monkeypatch.setattr(monitoring, "_poll_backoff_record", lambda host_id, ok: seen["backoff"].append((host_id, ok)))
    monkeypatch.setattr(monitoring, "_poll_backoff_should_skip", lambda host_id: False)
    monkeypatch.setattr(monitoring, "_run_retention_cleanup_throttled", nothing)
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
