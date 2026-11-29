"""What a user owns by name stays with that user's account.

Jobs, deployments, upgrade campaigns, backup policies, compliance
assignments, dashboards and report definitions store the username of their
owner (``routes.db.users.USERNAME_OWNER_COLUMNS``). Owner checks compare
that name with the caller's, and work that runs later runs with that user's
rights. So the stored name must never come to mean another person:

- deleting an account stores its objects under a name no account can take;
- renaming an account takes its objects along;
- a name an account takes (a new account, a rename) brings nothing along.

Invented data only.
"""

from __future__ import annotations

import netcontrol.app as app_module
import pytest
import routes.database as db
from netcontrol import account_rules
from starlette.testclient import TestClient

from mcp_helpers import CsrfClient, admin_client, user_client

AD_HOC_IP = "192.0.2.30"
IMAGE_MAP = {"C9200": "cat9k_iosxe.17.15.05.SPA.bin"}


async def _user(username: str, role: str = "user") -> int:
    return await db.create_user(username, "h" * 64, "s" * 16, role=role)


async def _owned_by(name: str, tag: str) -> None:
    """One object per owner column, stored as owned by ``name``."""
    group_id = await db.create_group(f"grp-{tag}")
    playbook_id = await db.create_playbook(f"pb-{tag}", f"pb_{tag}.py")
    profile_id = await db.create_compliance_profile(name=f"profile-{tag}")
    credential_id = await db.create_credential(f"cred-{tag}", "login", "enc", is_service=True)
    await db.create_job(playbook_id, group_id, launched_by=name)
    await db.create_deployment(f"dep-{tag}", group_id, credential_id, created_by=name)
    await db.create_upgrade_campaign(f"camp-{tag}", "", IMAGE_MAP, {}, name)
    await db.create_config_backup_policy(f"policy-{tag}", group_id, None, created_by=name)
    await db.create_compliance_assignment(profile_id, group_id, credential_id, assigned_by=name)
    await db.create_dashboard(f"dash-{tag}", owner=name)
    await db.create_report_definition(f"report-{tag}", created_by=name)


async def _owners() -> dict[str, list[str]]:
    """The stored owner names, by ``table.column``."""
    conn = await db.get_db(read_only=True)
    try:
        found = {}
        for table, column in db.USERNAME_OWNER_COLUMNS:
            cursor = await conn.execute(f"SELECT {column} FROM {table} ORDER BY id")  # noqa: S608 - fixed names
            found[f"{table}.{column}"] = [row[0] for row in await cursor.fetchall()]
        return found
    finally:
        await conn.close()


def _each(owners: dict[str, list[str]]) -> set[str]:
    """Every stored owner name; fails when a column holds no row at all."""
    for key, names in owners.items():
        assert names, f"no row in {key}"
    return {name for names in owners.values() for name in names}


def test_a_former_owner_name_is_reserved():
    former = account_rules.former_user_name("alice", 7)
    assert former == "(deleted #7) alice"
    assert account_rules.former_user_name("alice") == "(deleted) alice"
    for name in (former, "(deleted) alice", "(Deleted #1) bob", "  (deleted"):
        assert account_rules.username_problem(name.strip()) == "This username is reserved"
    assert account_rules.username_problem("deleted-alice") is None


async def test_deleting_an_account_keeps_its_objects_from_a_later_account_of_that_name():
    await db.init_db()
    await _user("root-admin", role="admin")
    first = await _user("alice")
    await _owned_by("alice", "a")

    assert await db.delete_user_guarded(first) == "deleted"

    former = f"(deleted #{first}) alice"
    assert _each(await _owners()) == {former}
    # The name is free again, and its new holder owns none of it.
    second = await _user("alice")
    assert second != first
    assert _each(await _owners()) == {former}
    assert await db.list_dashboards(owner="alice") == []


async def test_a_delete_refused_for_the_last_admin_changes_no_owner():
    await db.init_db()
    only_admin = await _user("solo", role="admin")
    await _owned_by("solo", "s")

    assert await db.delete_user_guarded(only_admin) == "last_admin"

    assert _each(await _owners()) == {"solo"}


async def test_renaming_an_account_takes_its_objects_along():
    await db.init_db()
    user_id = await _user("alice")
    await _owned_by("alice", "a")
    # Left under the new name by an account that no longer exists.
    await _owned_by("alice-smith", "old")

    assert await db.update_user_admin(user_id, username="alice-smith") is True

    owners = await _owners()
    for key, names in owners.items():
        assert names == ["alice-smith", "(deleted) alice-smith"], key
    # The old name is free; an account that takes it gets nothing.
    await _user("alice")
    assert _each(await _owners()) == {"alice-smith", "(deleted) alice-smith"}


async def test_an_update_that_keeps_the_name_changes_no_owner():
    await db.init_db()
    user_id = await _user("alice")
    await _owned_by("alice", "a")

    assert await db.update_user_admin(user_id, username="alice", display_name="Alice") is True
    assert await db.update_user_admin(user_id, role="admin") is True

    assert _each(await _owners()) == {"alice"}


async def test_a_new_account_does_not_inherit_what_is_stored_under_its_name():
    await db.init_db()
    # Objects of an account that was removed before owners were renamed on
    # delete (or outside the application): no account holds the name.
    await _owned_by("ghost", "g")
    await _owned_by("api-token", "t")

    await _user("ghost")

    owners = await _owners()
    for key, names in owners.items():
        assert names == ["(deleted) ghost", "api-token"], key


# ── Through the API ─────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def _sign_in(username: str) -> CsrfClient:
    client = TestClient(app_module.app, raise_server_exceptions=False)
    resp = client.post("/api/auth/login", json={"username": username, "password": "password123"})
    assert resp.status_code == 200, resp.text
    return CsrfClient(client, resp.json().get("csrf_token", ""))


def test_a_new_account_with_a_deleted_users_name_cannot_touch_that_users_campaign(admin):
    features = ["upgrades", "upgrades.write"]
    alice = user_client(admin, "alice", features=features)
    created = alice.post(
        "/api/upgrades/campaigns", json={"name": "alice-camp", "ad_hoc_ips": [AD_HOC_IP], "image_map": IMAGE_MAP}
    )
    assert created.status_code == 200, created.text
    cid = int(created.json()["id"])
    account = next(u for u in admin.get("/api/admin/users").json() if u["username"] == "alice")

    assert admin.delete(f"/api/admin/users/{account['id']}").status_code == 200
    # The same name again, with the same access group.
    again = admin.post(
        "/api/admin/users",
        json={"username": "alice", "password": "password123", "role": "user", "group_ids": account["group_ids"]},
    )
    assert again.status_code == 201, again.text
    new_alice = _sign_in("alice")

    update = {"name": "taken", "ad_hoc_ips": [AD_HOC_IP], "image_map": IMAGE_MAP}
    assert new_alice.patch(f"/api/upgrades/campaigns/{cid}", json=update).status_code == 403
    assert new_alice.delete(f"/api/upgrades/campaigns/{cid}").status_code == 403
    campaign = admin.get(f"/api/upgrades/campaigns/{cid}").json()
    assert campaign["name"] == "alice-camp"
    assert campaign["created_by"] == f"(deleted #{account['id']}) alice"
    # A campaign of the new account is its own.
    own = new_alice.post(
        "/api/upgrades/campaigns", json={"name": "new-camp", "ad_hoc_ips": [AD_HOC_IP], "image_map": IMAGE_MAP}
    )
    assert own.status_code == 200, own.text
    assert new_alice.delete(f"/api/upgrades/campaigns/{int(own.json()['id'])}").status_code == 200


def test_a_renamed_user_keeps_their_campaign(admin):
    features = ["upgrades", "upgrades.write"]
    alice = user_client(admin, "alice", features=features)
    created = alice.post(
        "/api/upgrades/campaigns", json={"name": "alice-camp", "ad_hoc_ips": [AD_HOC_IP], "image_map": IMAGE_MAP}
    )
    cid = int(created.json()["id"])
    account = next(u for u in admin.get("/api/admin/users").json() if u["username"] == "alice")

    renamed = admin.put(f"/api/admin/users/{account['id']}", json={"username": "alice-smith"})
    assert renamed.status_code == 200, renamed.text

    update = {"name": "renamed-camp", "ad_hoc_ips": [AD_HOC_IP], "image_map": IMAGE_MAP}
    assert _sign_in("alice-smith").patch(f"/api/upgrades/campaigns/{cid}", json=update).status_code == 200
    assert admin.get(f"/api/upgrades/campaigns/{cid}").json()["created_by"] == "alice-smith"
