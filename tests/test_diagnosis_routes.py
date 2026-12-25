"""The diagnosis runbook API: create, read, change and delete, who may do each,
what is refused and what is audited."""

from __future__ import annotations

import netcontrol.app as app_module
import pytest
import routes.database as db
from fastapi.testclient import TestClient

from mcp_helpers import admin_client, user_client

API = "/api/diagnosis/runbooks"


def body(**extra) -> dict:
    return {
        "name": "Interface down",
        "device_types": ["cisco_ios"],
        "findings": {"interface_down": "The interface is down."},
        "steps": [
            {
                "kind": "show",
                "label": "Interfaces",
                "params": {"commands": ["show ip interface brief"]},
                "on_fail": "finish:interface_down",
            },
            {"kind": "poll", "label": "CPU", "params": {"metric": "cpu_percent", "operator": "<", "expected": 90}},
        ],
        **extra,
    }


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def custom(client, query=""):
    """The runbooks listed, without the built-in ones."""
    return [r for r in client.get(API + query).json()["runbooks"] if not r["built_in"]]


def writer(admin, name="writer"):
    return user_client(admin, name, features=["jobs", "jobs.write"])


async def audited() -> list[tuple[str, str]]:
    events = await db.get_audit_events(limit=200)
    return [(e["action"], e["user"]) for e in reversed(events) if e["action"].startswith("diagnosis_runbook.")]


def test_create_read_change_and_delete(admin):
    made = admin.post(API, json=body(built_in=True, version=7, created_by="someone"))
    assert made.status_code == 201, made.text
    runbook = made.json()
    assert (runbook["version"], runbook["built_in"], runbook["created_by"]) == (1, False, "admin")
    assert [s["position"] for s in runbook["steps"]] == [1, 2]
    assert runbook["steps"][0]["on_fail"] == "finish:interface_down"
    url = f"{API}/{runbook['id']}"

    assert admin.get(url).json() == runbook
    assert [r["id"] for r in custom(admin)] == [runbook["id"]]
    assert custom(admin, "?device_type=cisco_ios") == [runbook]
    assert custom(admin, "?device_type=juniper_junos") == []

    changed = admin.put(url, json=body(name="Port down", steps=body()["steps"][1:], version=1))
    assert changed.status_code == 200, changed.text
    assert (changed.json()["version"], changed.json()["name"]) == (2, "Port down")
    assert [s["kind"] for s in changed.json()["steps"]] == ["poll"]

    assert admin.delete(url).status_code == 200
    assert admin.get(url).status_code == 404
    assert admin.put(url, json=body()).status_code == 404
    assert admin.delete(url).status_code == 404
    assert admin.get(f"{API}/99999999999").status_code == 404


def test_a_refused_step_says_why_and_stores_and_changes_nothing(admin):
    url = f"{API}/{admin.post(API, json=body()).json()['id']}"
    before = admin.get(url).json()
    bad = body(steps=[{"kind": "show", "label": "No", "params": {"commands": ["reload"]}}])
    for answer in (admin.post(API, json=bad), admin.put(url, json=bad)):
        assert answer.status_code == 400
        assert answer.json()["error"]["message"] == (
            "Step 1: 'reload' is not on the allow list of any device type of this runbook"
        )
    assert custom(admin) == [before]


def test_a_save_over_someone_elses_newer_version_is_refused(admin):
    url = f"{API}/{admin.post(API, json=body()).json()['id']}"
    other = writer(admin)
    assert other.put(url, json=body(name="Theirs", version=1)).status_code == 200
    late = admin.put(url, json=body(name="Mine", version=1))
    assert late.status_code == 409 and "changed by someone else" in late.json()["error"]["message"]
    assert (admin.get(url).json()["name"], admin.get(url).json()["version"]) == ("Theirs", 2)


async def test_who_may_read_change_and_delete(admin):
    mine = writer(admin, "owner")
    url = f"{API}/{mine.post(API, json=body()).json()['id']}"
    reader = user_client(admin, "reader", features=["jobs"])
    nobody = user_client(admin, "nobody", features=["inventory"])
    other = writer(admin, "other")

    anonymous = TestClient(app_module.app, raise_server_exceptions=False)
    assert anonymous.get(API).status_code == 401
    assert anonymous.get(url).status_code == 401
    assert nobody.get(API).status_code == 403
    assert nobody.get(url).status_code == 403

    assert reader.get(url).status_code == 200
    assert reader.post(API, json=body()).status_code == 403
    assert reader.put(url, json=body(name="x")).status_code == 403
    assert reader.delete(url).status_code == 403

    # jobs.write edits a shared runbook; deleting it is for its creator or an admin.
    assert other.put(url, json=body(name="Edited")).status_code == 200
    assert other.delete(url).status_code == 403
    assert mine.get(url).json()["created_by"] == "owner"
    assert mine.delete(url).status_code == 200

    second = f"{API}/{mine.post(API, json=body()).json()['id']}"
    assert admin.delete(second).status_code == 200

    # Refused and read-only requests leave no audit event.
    assert await audited() == [
        ("diagnosis_runbook.create", "owner"),
        ("diagnosis_runbook.update", "other"),
        ("diagnosis_runbook.delete", "owner"),
        ("diagnosis_runbook.create", "owner"),
        ("diagnosis_runbook.delete", "admin"),
    ]


def test_a_user_limited_to_some_device_groups_can_use_runbooks(admin):
    group = admin.post("/api/inventory", json={"name": "Lab"})
    assert group.status_code == 201, group.text
    limited = user_client(admin, "limited", features=["jobs", "jobs.write"], write_groups=[group.json()["id"]])
    assert limited.post(API, json=body()).status_code == 201
    assert len(custom(limited)) == 1


async def test_a_built_in_runbook_is_read_only_even_for_an_admin(admin):
    definition = admin.post(API, json=body()).json()
    runbook_id = await db.create_diagnosis_runbook(definition, created_by="", built_in=True)
    url = f"{API}/{runbook_id}"
    before = admin.get(url).json()
    assert before["built_in"] is True
    assert admin.put(url, json=body(name="x")).status_code == 403
    assert admin.delete(url).status_code == 403
    assert not await db.update_diagnosis_runbook(runbook_id, definition)
    assert not await db.delete_diagnosis_runbook(runbook_id)
    assert admin.get(url).json() == before
