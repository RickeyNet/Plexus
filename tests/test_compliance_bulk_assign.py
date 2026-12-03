"""Bulk compliance assignments of host profiles to inventory groups.

``POST /api/compliance/assignments/bulk`` assigns every listed profile to
every listed group in one request: everything is validated before anything
is created, and a pair that is already assigned is skipped, not refused.
The scoped-caller case lives in tests/test_object_scope_features.py.

Every name here is invented.
"""

from __future__ import annotations

import asyncio

import pytest
import routes.database as db_module
from netcontrol.routes import state

from mcp_helpers import CsrfClient, admin_client

BULK = "/api/compliance/assignments/bulk"


@pytest.fixture
def api(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _made(api: CsrfClient, url: str, body: dict) -> int:
    resp = api.post(url, json=body)
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


@pytest.fixture
def env(api) -> dict:
    rule = {"name": "ntp", "type": "must_contain", "pattern": "ntp server"}
    return {
        "profiles": [
            _made(api, "/api/compliance/profiles", {"name": f"bulk-profile-{i}", "rules": [rule]}) for i in (1, 2)
        ],
        "groups": [_made(api, "/api/inventory", {"name": f"bulk-group-{i}"}) for i in (1, 2, 3)],
        "cred": _made(api, "/api/credentials", {"name": "bulk-cred", "username": "svc", "password": "x"}),
    }


def _bulk(api: CsrfClient, profile_ids: list[int], group_ids: list[int], credential_id: int, **extra):
    body = {"profile_ids": profile_ids, "group_ids": group_ids, "credential_id": credential_id, **extra}
    return api.post(BULK, json=body)


def _pairs(api: CsrfClient) -> set[tuple[int, int]]:
    return {(a["profile_id"], a["group_id"]) for a in api.get("/api/compliance/assignments").json()}


def test_bulk_assign_creates_every_pair_once(api, env):
    profiles, groups = env["profiles"], env["groups"][:2]
    resp = _bulk(api, profiles + profiles[:1], groups + groups, env["cred"], interval_seconds=7200)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    expected = {(p, g) for p in profiles for g in groups}
    assert body["created_count"] == 4 and body["skipped_count"] == 0 and body["skipped"] == []
    assert {(c["profile_id"], c["group_id"]) for c in body["created"]} == expected
    assert len({c["id"] for c in body["created"]}) == 4
    listed = api.get("/api/compliance/assignments").json()
    assert len(listed) == 4
    assert all(a["interval_seconds"] == 7200 and a["credential_id"] == env["cred"] for a in listed)
    assert {a["assigned_by"] for a in listed} == {"admin"}
    events = api.get("/api/admin/audit-events?limit=20").json()
    audit = next(e for e in events if e["action"] == "assignment.bulk_created")
    assert "created=4 skipped=0" in audit["detail"]


def test_bulk_assign_skips_existing_pairs(api, env):
    p1, p2 = env["profiles"]
    g1, g2, g3 = env["groups"]
    assert _bulk(api, [p1], [g1], env["cred"]).status_code == 201

    again = _bulk(api, [p1, p2], [g1, g2, g3], env["cred"])
    assert again.status_code == 201, again.text
    body = again.json()
    assert body["created_count"] == 5 and body["skipped_count"] == 1
    assert body["skipped"] == [{"profile_id": p1, "group_id": g1}]
    assert _pairs(api) == {(p, g) for p in (p1, p2) for g in (g1, g2, g3)}

    repeat = _bulk(api, [p1, p2], [g1, g2, g3], env["cred"]).json()
    assert repeat["created"] == [] and repeat["skipped_count"] == 6


def test_bulk_assign_validates_everything_first(api, env):
    profiles, groups, cred = env["profiles"], env["groups"], env["cred"]
    unknown_profile = _bulk(api, [profiles[0], 999999], groups, cred)
    assert unknown_profile.status_code == 404 and "Compliance profile not found" in unknown_profile.text
    unknown_group = _bulk(api, profiles, [groups[0], 999999], cred)
    assert unknown_group.status_code == 404 and "Inventory group not found" in unknown_group.text
    assert _bulk(api, profiles, groups, 999999).status_code == 404
    # A credential owned by nobody is not usable by the caller.
    unowned = asyncio.run(db_module.create_credential("bulk-unowned", "nobody", "x"))
    assert _bulk(api, profiles, groups, unowned).status_code == 403
    assert _pairs(api) == set()


def test_bulk_assign_rejects_empty_lists(api, env):
    assert _bulk(api, [], env["groups"], env["cred"]).status_code == 422
    assert _bulk(api, env["profiles"], [], env["cred"]).status_code == 422
    assert _bulk(api, list(range(1, 52)), env["groups"], env["cred"]).status_code == 422


def test_bulk_assign_clamps_the_interval(api, env):
    p1, p2 = env["profiles"]
    g1 = env["groups"][0]
    assert _bulk(api, [p1], [g1], env["cred"], interval_seconds=60).status_code == 201
    assert _bulk(api, [p2], [g1], env["cred"], interval_seconds=10**9).status_code == 201
    intervals = {a["profile_id"]: a["interval_seconds"] for a in api.get("/api/compliance/assignments").json()}
    assert intervals == {
        p1: state.COMPLIANCE_ASSIGNMENT_MIN_INTERVAL,
        p2: state.COMPLIANCE_ASSIGNMENT_MAX_INTERVAL,
    }
