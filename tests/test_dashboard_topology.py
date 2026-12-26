"""Tests for the topology section of GET /api/dashboard.

Covers, with no network access:
  * db filter   - ``list_topology_entity_states`` state filter, worst-first
                  ordering and limit; ``count_topology_entity_states``
  * aggregate   - ``dashboard_topology_summary`` counts per state, per
                  provider and per source and entity type, problem rows
                  (labels, ordering, cap)
  * HTTP API    - the ``topology`` section of /api/dashboard, and its gate
                  on the monitoring feature (the cache is shared, the gate is
                  per user)

All names are invented.
"""

from __future__ import annotations

import asyncio

import netcontrol.app as app_module
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module

T0 = "2026-01-01 00:00:00"
T1 = "2026-01-02 00:00:00"
T2 = "2026-01-03 00:00:00"


def _entity(provider: str, org_ref: int, entity_type: str, entity_id: str, state: str, **extra) -> dict:
    return {
        "provider": provider,
        "org_ref": org_ref,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "name": extra.pop("name", f"{entity_type}-{entity_id}"),
        "state": state,
        "raw_status": extra.pop("raw_status", state),
        "site": extra.pop("site", ""),
        "model": "",
        "host_id": extra.pop("host_id", None),
        "meta": {},
    }


async def _seed() -> None:
    """Cato org 11: three sites, all up at T0; site a down and b degraded at
    T1; c down too at T2. AWS org 21: one VPN connection up, one unknown."""
    cato = lambda a, b, c: [  # noqa: E731
        _entity("cato", 11, "site", "a", a, name="Branch A"),
        _entity("cato", 11, "site", "b", b, name="Branch B"),
        _entity("cato", 11, "tunnel", "c", c, name="Tunnel C", site="Branch A"),
    ]
    await db_module.apply_topology_entity_states("cato", 11, cato("up", "up", "up"), org_name="Example Cato", now=T0)
    await db_module.apply_topology_entity_states(
        "cato", 11, cato("down", "degraded", "up"), org_name="Example Cato", now=T1
    )
    await db_module.apply_topology_entity_states(
        "cato", 11, cato("down", "degraded", "down"), org_name="Example Cato", now=T2
    )
    await db_module.apply_topology_entity_states(
        "aws",
        21,
        [_entity("aws", 21, "vpn_connection", "vpn-1", "up"), _entity("aws", 21, "vpn_connection", "vpn-2", "unknown")],
        now=T0,
    )


# ── db filter ────────────────────────────────────────────────────────────────


async def test_list_states_filters_orders_worst_first_and_limits():
    await _seed()
    rows = await db_module.list_topology_entity_states(states=("down", "degraded"), worst_first=True)
    assert [(r["entity_id"], r["state"], r["state_since"]) for r in rows] == [
        ("c", "down", T2),
        ("a", "down", T1),
        ("b", "degraded", T1),
    ]
    limited = await db_module.list_topology_entity_states(states=["down", "degraded"], worst_first=True, limit=2)
    assert [r["entity_id"] for r in limited] == ["c", "a"]
    only_down = await db_module.list_topology_entity_states(provider="cato", states=["down"])
    assert sorted(r["entity_id"] for r in only_down) == ["a", "c"]
    assert await db_module.list_topology_entity_states(states=[]) == []
    # Unfiltered behaviour is unchanged: every entity, provider order.
    every = await db_module.list_topology_entity_states()
    assert [r["provider"] for r in every] == ["aws", "aws", "cato", "cato", "cato"]


async def test_count_states_groups_by_source_type_and_state():
    await _seed()
    rows = await db_module.count_topology_entity_states()
    assert [(r["provider"], r["org_ref"], r["entity_type"], r["state"], r["count"]) for r in rows] == [
        ("aws", 21, "vpn_connection", "unknown", 1),
        ("aws", 21, "vpn_connection", "up", 1),
        ("cato", 11, "site", "degraded", 1),
        ("cato", 11, "site", "down", 1),
        ("cato", 11, "tunnel", "down", 1),
    ]


async def test_count_states_keeps_two_orgs_of_one_provider_apart():
    await _seed()
    await db_module.apply_topology_entity_states(
        "cato", 12, [_entity("cato", 12, "site", "z", "up", name="Branch Z")], org_name="Other Cato", now=T0
    )
    rows = await db_module.count_topology_entity_states()
    sites = {
        (r["org_ref"], r["state"]): r["count"] for r in rows if r["provider"] == "cato" and r["entity_type"] == "site"
    }
    assert sites == {(11, "degraded"): 1, (11, "down"): 1, (12, "up"): 1}


# ── aggregate ────────────────────────────────────────────────────────────────


async def test_dashboard_summary_counts_and_problems():
    await _seed()
    summary = await tracking.dashboard_topology_summary()
    assert summary["entity_counts"] == {
        "up": 1,
        "degraded": 1,
        "down": 2,
        "unknown": 1,
        "muted": 0,
        "not_monitored": 0,
        "total": 5,
    }
    assert summary["by_provider"] == {
        "aws": {"up": 1, "degraded": 0, "down": 0, "unknown": 1, "muted": 0, "not_monitored": 0},
        "cato": {"up": 0, "degraded": 1, "down": 2, "unknown": 0, "muted": 0, "not_monitored": 0},
    }
    assert summary["by_source"] == [
        {
            "provider": "aws",
            "org_ref": 21,
            "entity_type": "vpn_connection",
            "up": 1,
            "degraded": 0,
            "down": 0,
            "unknown": 1,
            "muted": 0,
            "not_monitored": 0,
        },
        {
            "provider": "cato",
            "org_ref": 11,
            "entity_type": "site",
            "up": 0,
            "degraded": 1,
            "down": 1,
            "unknown": 0,
            "muted": 0,
            "not_monitored": 0,
        },
        {
            "provider": "cato",
            "org_ref": 11,
            "entity_type": "tunnel",
            "up": 0,
            "degraded": 0,
            "down": 1,
            "unknown": 0,
            "muted": 0,
            "not_monitored": 0,
        },
    ]
    assert summary["problem_count"] == 3
    first = summary["problems"][0]
    assert first == {
        "provider": "cato",
        "provider_label": tracking.PROVIDER_LABELS["cato"],
        "org_ref": 11,
        "org_name": "Example Cato",
        "entity_type": "tunnel",
        "type_label": tracking.TYPE_LABELS["tunnel"],
        "entity_id": "c",
        "name": "Tunnel C",
        "site": "Branch A",
        "host_id": None,
        "state": "down",
        "raw_status": "down",
        "since": T2,
    }
    assert [p["entity_id"] for p in summary["problems"]] == ["c", "a", "b"]


async def test_dashboard_summary_caps_problems_but_not_counts():
    await _seed()
    summary = await tracking.dashboard_topology_summary(limit=1)
    assert [p["entity_id"] for p in summary["problems"]] == ["c"]
    assert summary["problem_count"] == 3


async def test_dashboard_summary_empty():
    summary = await tracking.dashboard_topology_summary()
    assert summary == {
        "entity_counts": {"up": 0, "degraded": 0, "down": 0, "unknown": 0, "muted": 0, "not_monitored": 0, "total": 0},
        "by_provider": {},
        "by_source": [],
        "problem_count": 0,
        "problems": [],
    }


# ── mutes ────────────────────────────────────────────────────────────────────


async def _seed_branch() -> None:
    """Meraki org 31: two down devices at Branch-12, one up at Hub."""
    await db_module.apply_topology_entity_states(
        "meraki",
        31,
        [
            _entity("meraki", 31, "device", "d:Q2XX-AAAA-0001", "down", name="Branch-12 MX", site="Branch-12"),
            _entity("meraki", 31, "device", "d:Q2XX-AAAA-0002", "down", name="Branch-12 AP", site="Branch-12"),
            _entity("meraki", 31, "device", "d:Q2XX-AAAA-0003", "up", name="Hub MX", site="Hub"),
        ],
        org_name="Example Org",
        now=T0,
    )


async def _mute(entity_id: str) -> None:
    await db_module.create_topology_mute(
        "meraki", 31, "entity", entity_type="device", entity_id=entity_id, reason="not installed", created_by="admin"
    )


async def test_muted_problem_leaves_dashboard_counts_and_list():
    await _seed_branch()
    await _mute("d:Q2XX-AAAA-0001")
    summary = await tracking.dashboard_topology_summary()
    assert summary["entity_counts"] == {
        "up": 1,
        "degraded": 0,
        "down": 1,
        "unknown": 0,
        "muted": 1,
        "not_monitored": 0,
        "total": 3,
    }
    assert summary["by_provider"]["meraki"] == {
        "up": 1,
        "degraded": 0,
        "down": 1,
        "unknown": 0,
        "muted": 1,
        "not_monitored": 0,
    }
    assert summary["problem_count"] == 1
    assert [p["entity_id"] for p in summary["problems"]] == ["d:Q2XX-AAAA-0002"]
    (row,) = summary["by_source"]
    assert row["down"] == 1 and row["muted"] == 1 and row["up"] == 1


async def test_muted_up_entity_is_still_counted_up():
    await _seed_branch()
    await _mute("d:Q2XX-AAAA-0003")
    summary = await tracking.dashboard_topology_summary()
    assert summary["entity_counts"] == {
        "up": 1,
        "degraded": 0,
        "down": 2,
        "unknown": 0,
        "muted": 0,
        "not_monitored": 0,
        "total": 3,
    }
    assert summary["problem_count"] == 2


async def test_site_mute_hides_every_problem_of_the_site():
    await _seed()
    await _seed_branch()
    await db_module.create_topology_mute("meraki", 31, "site", site="Branch-12", reason="not installed", created_by="a")
    summary = await tracking.dashboard_topology_summary(limit=2)
    assert summary["entity_counts"]["muted"] == 2 and summary["entity_counts"]["total"] == 8
    assert summary["by_provider"]["meraki"]["down"] == 0 and summary["by_provider"]["meraki"]["muted"] == 2
    assert summary["by_provider"]["cato"]["muted"] == 0
    # Only the Cato problems are left; the cut to ``limit`` comes after the mutes.
    assert summary["problem_count"] == 3
    assert [p["entity_id"] for p in summary["problems"]] == ["c", "a"]


# ── HTTP API ─────────────────────────────────────────────────────────────────


def _cached_dashboard() -> dict:
    """The shared, unscoped dashboard payload the cache holds now."""
    cached = app_module._dashboard_cache.peek(app_module._DASHBOARD_KEY)
    assert cached is not None
    return cached.value


@pytest.fixture
def client(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-dashboard-topology")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")
    # The dashboard cache is module state shared by every test.
    app_module._dashboard_cache.clear()

    from starlette.testclient import TestClient

    test_client = TestClient(app_module.app, raise_server_exceptions=False)
    test_client.__enter__()
    request.addfinalizer(lambda: test_client.__exit__(None, None, None))
    asyncio.run(_seed())
    resp = test_client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    assert resp.status_code == 200, resp.text
    return test_client, resp.json().get("csrf_token", "")


def _create_user(test_client, csrf: str, username: str, features: list[str]) -> None:
    """As the admin, create a non-admin user with exactly ``features``."""
    group_id = asyncio.run(db_module.create_access_group(f"{username} group", "", features))
    resp = test_client.post(
        "/api/admin/users",
        json={"username": username, "password": "password123", "role": "user", "group_ids": [group_id]},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 201, resp.text


def _login(test_client, username: str) -> None:
    resp = test_client.post("/api/auth/login", json={"username": username, "password": "password123"})
    assert resp.status_code == 200, resp.text


def _login_user(test_client, csrf: str, username: str, features: list[str]) -> None:
    """Create a non-admin user with exactly ``features`` and log in as them."""
    _create_user(test_client, csrf, username, features)
    _login(test_client, username)


def test_dashboard_includes_topology_for_admin(client):
    test_client, _csrf = client
    resp = test_client.get("/api/dashboard")
    assert resp.status_code == 200, resp.text
    topology = resp.json()["topology"]
    assert topology["entity_counts"]["down"] == 2
    assert topology["problem_count"] == 3
    assert [p["entity_id"] for p in topology["problems"]] == ["c", "a", "b"]
    assert {(r["provider"], r["org_ref"], r["entity_type"]) for r in topology["by_source"]} == {
        ("aws", 21, "vpn_connection"),
        ("cato", 11, "site"),
        ("cato", 11, "tunnel"),
    }


def test_dashboard_omits_topology_without_monitoring_feature(client):
    test_client, csrf = client
    # Warm the shared cache as admin first: the gate must apply after it.
    assert "topology" in test_client.get("/api/dashboard").json()
    _login_user(test_client, csrf, "viewer", ["dashboard"])
    resp = test_client.get("/api/dashboard")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # Only the counts: every other key belongs to a feature this user lacks.
    assert set(body) == {"stats"}
    # The cached object itself still carries every section for other users.
    assert set(_cached_dashboard()) >= {
        "topology",
        "device_health",
        "open_alerts",
        "monitoring",
        "recent_jobs",
        "groups",
    }


def test_dashboard_includes_topology_with_monitoring_feature(client):
    test_client, csrf = client
    _login_user(test_client, csrf, "operator", ["dashboard", "monitoring"])
    resp = test_client.get("/api/dashboard")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["topology"]["entity_counts"]["total"] == 5
    assert {"device_health", "open_alerts", "monitoring"} <= set(body)
    assert "recent_jobs" not in body and "groups" not in body


async def _seed_jobs() -> None:
    """One job launched by the admin and one by ``jobs-user``."""
    from routes.db import jobs as jobs_db, playbooks as playbooks_db

    playbook_id = await playbooks_db.create_playbook("Example check", "example_check.py")
    await jobs_db.create_job(playbook_id, None, launched_by="admin")
    await jobs_db.create_job(playbook_id, None, launched_by="jobs-user")


def test_dashboard_jobs_and_groups_follow_features(client):
    test_client, csrf = client
    # The account before its job: a name an account takes brings no stored
    # jobs along (routes.db.users.USERNAME_OWNER_COLUMNS).
    _create_user(test_client, csrf, "jobs-user", ["dashboard", "jobs", "inventory"])
    asyncio.run(_seed_jobs())
    # The admin sees every user's jobs; the shared cache holds them too.
    admin_jobs = test_client.get("/api/dashboard").json()["recent_jobs"]
    assert {job["launched_by"] for job in admin_jobs} >= {"admin", "jobs-user"}
    _login(test_client, "jobs-user")
    resp = test_client.get("/api/dashboard")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # A non-admin sees only the jobs they launched, even from the shared cache.
    assert body["recent_jobs"] and {job["launched_by"] for job in body["recent_jobs"]} == {"jobs-user"}
    # The job counts cover the same jobs; the admin's count covers both.
    assert body["stats"]["total_jobs"] == 1
    assert _cached_dashboard()["stats"]["total_jobs"] == 2
    assert isinstance(body["groups"], list)
    assert not {"device_health", "open_alerts", "monitoring", "topology"} & set(body)
    # The cache was not changed by the per-user filter.
    cached = _cached_dashboard()["recent_jobs"]
    assert {job["launched_by"] for job in cached} >= {"admin", "jobs-user"}


def test_dashboard_lists_a_host_never_polled_apart_from_device_health(client):
    """A host with no poll is in ``unpolled_devices`` (identity only), not in
    ``device_health``, whose figures keep covering the polled hosts."""
    test_client, csrf = client

    async def _seed_hosts() -> tuple[int, int]:
        group_id = await db_module.create_group("Never polled group")
        polled = await db_module.add_host(group_id, "polled-a", "192.0.2.11")
        fresh = await db_module.add_host(group_id, "fresh-b", "192.0.2.12")
        await db_module.create_monitoring_poll(polled, poll_status="ok")
        return polled, fresh

    polled, fresh = asyncio.run(_seed_hosts())
    app_module._dashboard_cache.clear()
    body = test_client.get("/api/dashboard").json()
    # The seeded estate has hosts with no poll too: they are listed, not polled.
    assert polled in [r["host_id"] for r in body["device_health"]]
    assert fresh not in [r["host_id"] for r in body["device_health"]]
    unpolled = {r["host_id"]: r for r in body["unpolled_devices"]}
    assert polled not in unpolled
    assert (unpolled[fresh]["hostname"], unpolled[fresh]["ip_address"]) == ("fresh-b", "192.0.2.12")
    assert set(unpolled).isdisjoint(r["host_id"] for r in body["device_health"])
    # The feature gate drops the key with the rest of the monitoring data.
    _login_user(test_client, csrf, "dash-only", ["dashboard"])
    assert "unpolled_devices" not in test_client.get("/api/dashboard").json()
