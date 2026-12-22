"""Sharing a custom dashboard by role (``dashboards.shared_with``): which roles
and access groups may open it, that only its owner and admins change it, and
that its panels' data stays what the viewer may read."""

from __future__ import annotations

import asyncio
import importlib

import pytest
import routes.database as db

import pg_raw
from mcp_helpers import CsrfClient, admin_client, user_client

FEATURES = ["dashboard", "monitoring"]
PRIVATE = {"roles": [], "groups": []}


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _group_id(admin: CsrfClient, username: str) -> int:
    """The access group ``user_client`` made for ``username``."""
    groups = admin.get("/api/admin/access-groups").json()
    return next(g["id"] for g in groups if g["name"] == f"{username} access")


def _board(owner: CsrfClient, name: str = "Shared board", query: str = "{}") -> dict:
    board = owner.post("/api/dashboards", json={"name": name}).json()
    panel = owner.post(f"/api/dashboards/{board['id']}/panels", json={"title": "CPU", "metric_query_json": query})
    assert panel.status_code == 201, panel.text
    return {**board, "panel_id": panel.json()["id"]}


def _share(client: CsrfClient, board: dict, *, roles=(), groups=()):
    rule = {"roles": list(roles), "groups": list(groups)}
    return client.put(f"/api/dashboards/{board['id']}", json={"shared_with": rule})


def _names(client: CsrfClient) -> list[str]:
    return [d["name"] for d in client.get("/api/dashboards").json()["dashboards"]]


def test_an_access_group_it_is_shared_with_sees_it_and_others_do_not(admin) -> None:
    owner = user_client(admin, "share-owner", features=FEATURES)
    member = user_client(admin, "share-member", features=FEATURES)
    other = user_client(admin, "share-other", features=FEATURES)
    board = _board(owner)
    url = f"/api/dashboards/{board['id']}"

    # New dashboards are their owner's only.
    assert owner.get(url).json()["shared_with"] == PRIVATE
    assert member.get(url).status_code == 403 and _names(member) == []

    assert _share(admin, board, groups=[_group_id(admin, "share-member")]).status_code == 200
    seen = member.get(url)
    assert seen.status_code == 200, seen.text
    assert seen.json()["can_edit"] is False and "shared_with" not in seen.json()
    assert [p["title"] for p in seen.json()["panels"]] == ["CPU"]
    [listed] = member.get("/api/dashboards").json()["dashboards"]
    assert listed["owner"] == "share-owner" and listed["can_edit"] is False and "shared_with" not in listed
    assert other.get(url).status_code == 403 and _names(other) == []

    # Unsharing takes it away at once.
    assert _share(owner, board).json()["shared_with"] == PRIVATE
    assert member.get(url).status_code == 403 and _names(member) == []


def test_the_user_role_shares_it_with_every_dashboard_user(admin) -> None:
    owner = user_client(admin, "role-owner", features=FEATURES)
    viewer = user_client(admin, "role-viewer", features=FEATURES)
    no_feature = user_client(admin, "role-nofeature", features=["inventory"])
    board = _board(owner)
    url = f"/api/dashboards/{board['id']}"

    # The admin role alone adds nobody: admins see every dashboard anyway.
    assert _share(owner, board, roles=["admin"]).status_code == 200
    assert viewer.get(url).status_code == 403 and _names(viewer) == []

    assert _share(owner, board, roles=["user"]).status_code == 200
    assert viewer.get(url).status_code == 200 and _names(viewer) == ["Shared board"]
    # Sharing grants no feature.
    assert no_feature.get(url).status_code == 403
    assert no_feature.get("/api/dashboards").status_code == 403


def test_only_the_owner_and_admins_change_a_shared_dashboard(admin) -> None:
    owner = user_client(admin, "edit-owner", features=FEATURES)
    viewer = user_client(admin, "edit-viewer", features=FEATURES)
    board = _board(owner)
    url = f"/api/dashboards/{board['id']}"
    panel_url = f"{url}/panels/{board['panel_id']}"
    assert _share(owner, board, roles=["user"]).status_code == 200
    before = owner.get(url).json()

    refused = [
        viewer.put(url, json={"name": "Hijacked"}),
        _share(viewer, board),
        viewer.get(f"{url}/share-options"),
        viewer.post(f"{url}/panels", json={"title": "Mine"}),
        viewer.put(panel_url, json={"title": "Hijacked"}),
        viewer.delete(panel_url),
        viewer.delete(url),
    ]
    assert [r.status_code for r in refused] == [403] * len(refused)
    assert owner.get(url).json() == before

    # The owner's other changes leave the sharing alone.
    renamed = owner.put(url, json={"name": "Renamed"}).json()
    assert renamed["can_edit"] is True and renamed["shared_with"] == {"roles": ["user"], "groups": []}
    assert viewer.get(url).json()["name"] == "Renamed"
    assert admin.put(panel_url, json={"title": "By admin"}).status_code == 200


def test_an_owner_shares_only_with_their_own_access_groups(admin) -> None:
    owner = user_client(admin, "pick-owner", features=FEATURES)
    user_client(admin, "pick-other", features=FEATURES)
    mine, theirs = _group_id(admin, "pick-owner"), _group_id(admin, "pick-other")
    board = _board(owner)
    options_url = f"/api/dashboards/{board['id']}/share-options"

    assert owner.get(options_url).json() == {"groups": [{"id": mine, "name": "pick-owner access"}]}
    assert {mine, theirs} <= {g["id"] for g in admin.get(options_url).json()["groups"]}
    assert _share(owner, board, groups=[mine]).status_code == 200

    # A group they are not in and one that does not exist are both refused.
    for refused in (theirs, 999999):
        resp = _share(owner, board, groups=[refused])
        assert resp.status_code == 422 and "you belong to" in resp.text
    assert _share(owner, board, roles=["operator"]).status_code == 422
    assert owner.get(f"/api/dashboards/{board['id']}").json()["shared_with"] == {"roles": [], "groups": [mine]}

    # One an admin added may be kept by the owner, or dropped.
    assert _share(admin, board, groups=[mine, theirs]).status_code == 200
    assert {g["id"] for g in owner.get(options_url).json()["groups"]} == {mine, theirs}
    assert _share(owner, board, groups=[theirs]).status_code == 200


def test_leaving_or_deleting_the_access_group_ends_the_access(admin) -> None:
    owner = user_client(admin, "gone-owner", features=FEATURES)
    member = user_client(admin, "gone-member", features=FEATURES)
    stays = user_client(admin, "gone-stays", features=FEATURES)
    group, keep = _group_id(admin, "gone-member"), _group_id(admin, "gone-stays")
    member_id = next(u["id"] for u in admin.get("/api/admin/users").json() if u["username"] == "gone-member")
    board = _board(owner)
    url = f"/api/dashboards/{board['id']}"
    assert _share(admin, board, groups=[group]).status_code == 200
    assert member.get(url).status_code == 200

    asyncio.run(db.set_user_groups(member_id, [keep]))
    assert member.get(url).status_code == 403

    # A rule naming only a deleted group matches nobody: it does not read as open.
    asyncio.run(db.delete_access_group(group))
    assert member.get(url).status_code == 403 and stays.get(url).status_code == 403
    assert _names(stays) == []
    # The stale id may stay in the rule or be dropped.
    assert _share(owner, board, groups=[group]).status_code == 200
    assert _share(owner, board).status_code == 200


def test_panel_data_of_a_shared_dashboard_is_the_viewers_own(admin) -> None:
    async def seed() -> tuple[int, int, int, int]:
        shown, hidden = await db.create_group("share-shown"), await db.create_group("share-hidden")
        a = await db.add_host(shown, "shown.example.com", "192.0.2.71")
        b = await db.add_host(hidden, "hidden.example.com", "192.0.2.72")
        for host in (a, b):
            await db.create_metric_sample(host, "cpu_percent", 42.0)
        return shown, hidden, a, b

    shown, hidden, host_a, host_b = asyncio.run(seed())
    owner = user_client(admin, "data-owner", features=FEATURES, read_groups=[shown, hidden])
    viewer = user_client(admin, "data-viewer", features=FEATURES, read_groups=[shown])
    no_data = user_client(admin, "data-none", features=["dashboard"])
    board = _board(owner, query='{"metric": "cpu_percent", "host": "*"}')
    assert _share(owner, board, roles=["user"]).status_code == 200

    def hosts(client: CsrfClient, **params) -> set[int]:
        query = {"metric": "cpu_percent", "range": "1h", "step": "raw", "host": "*", **params}
        resp = client.get("/api/metrics/query", params=query)
        assert resp.status_code == 200, resp.text
        assert client is owner or "hidden.example.com" not in resp.text
        return {row["host_id"] for row in resp.json()["data"]}

    # The panel as the viewer opens it carries the query and no samples.
    [panel] = viewer.get(f"/api/dashboards/{board['id']}").json()["panels"]
    assert panel["metric_query_json"] == '{"metric": "cpu_percent", "host": "*"}'
    assert hosts(owner) == {host_a, host_b}
    assert hosts(viewer) == {host_a}
    # Naming the hidden host or its group in the panel opens neither.
    assert hosts(viewer, host=str(host_b)) == set()
    assert hosts(viewer, group=hidden) == set()
    # Without the monitoring feature the dashboard opens and its data does not.
    assert no_data.get(f"/api/dashboards/{board['id']}").status_code == 200
    assert no_data.get("/api/metrics/query", params={"metric": "cpu_percent"}).status_code == 403


def test_a_damaged_sharing_rule_shares_with_nobody(admin) -> None:
    owner = user_client(admin, "bad-owner", features=FEATURES)
    viewer = user_client(admin, "bad-viewer", features=FEATURES)
    board = _board(owner)
    for stored in ("{not json", '{"roles": ["everyone"]}', "[]", "{}"):
        asyncio.run(pg_raw.execute("UPDATE dashboards SET shared_with = $1 WHERE id = $2", stored, board["id"]))
        assert viewer.get(f"/api/dashboards/{board['id']}").status_code == 403, stored
        assert _names(viewer) == [], stored
        assert owner.get(f"/api/dashboards/{board['id']}").json()["shared_with"] == PRIVATE


def test_a_change_of_sharing_is_audited_once(admin) -> None:
    owner = user_client(admin, "audit-owner", features=FEATURES)
    board = _board(owner)
    for _ in range(2):
        assert _share(owner, board, roles=["user"]).status_code == 200
    rows = asyncio.run(pg_raw.fetch("SELECT \"user\", detail FROM audit_events WHERE action = 'dashboard.share'"))
    assert [(r["user"], r["detail"]) for r in rows] == [
        ("audit-owner", f"dashboard {board['id']} 'Shared board' shared with: roles user; access groups none")
    ]


async def test_the_migration_keeps_old_dashboards_private_and_runs_twice() -> None:
    migration = importlib.import_module("routes.migrations.0227_dashboard_shared_with")
    old = await db.create_dashboard("Old board", owner="someone")
    conn = await db.get_db()
    try:
        await conn.execute("ALTER TABLE dashboards DROP COLUMN shared_with")
        await conn.commit()
        await migration.up(conn)
        cursor = await conn.execute("SELECT shared_with FROM dashboards WHERE id = ?", (old["id"],))
        assert (await cursor.fetchone())[0] == ""
        await conn.execute("UPDATE dashboards SET shared_with = ? WHERE id = ?", ('{"roles": ["user"]}', old["id"]))
        await conn.commit()
        # A second run (a restart before it was recorded) keeps what is stored.
        await migration.up(conn)
    finally:
        await conn.close()
    kept = await db.get_dashboard(old["id"])
    assert kept is not None and kept["shared_with"] == '{"roles": ["user"]}'
