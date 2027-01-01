"""Admin Settings actions, stored checks and editing races on the real database."""

import json

import netcontrol.app as app_module
import pytest
import routes.database as db
from netcontrol import ansible_isolation as runner
from netcontrol.account_rules import API_TOKEN_USER
from netcontrol.ansible_stream import FRAME_BROKER, FRAME_OUTPUT

from mcp_helpers import admin_client, user_client

URL = "/api/ansible-environments"
PINS = {
    "ansible_core": "2.22.1",
    "collections": ["ansible.utils==6.1.1"],
    "packages": ["requests==2.34.2"],
}
BODY = {"name": "Device checks", "description": "Read device state", "pins": PINS}


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def _rows(client):
    response = client.get(URL)
    assert response.status_code == 200, response.text
    return {row["id"]: row for row in response.json()["environments"]}


def _create(client):
    response = client.post(URL, json=BODY)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _runner(monkeypatch, core="2.22.1", *, dependencies=None):
    """Only the wire peer is fake. The app parses the readings, not the submitted pins."""
    class Image:
        async def frames(self):
            env = {"network": "none", "server": "runner.example.com", "image": "sha256:" + "a" * 64}
            yield FRAME_BROKER, json.dumps({"type": "started", "environment": env}).encode()
            yield FRAME_OUTPUT, json.dumps({
                "ansible_core": core,
                "collections": ["ansible.utils==6.1.1"],
                "packages": [f"ansible-core=={core}", "ansible-runner==2.4.3", "requests==2.34.2"],
                "dependencies": {"missing": [], "incompatible": [], "unreadable": []} if dependencies is None else dependencies,
            }).encode()
            yield FRAME_BROKER, b'{"type":"ended","reason":"exited","exit_code":0}'

        async def close(self):
            pass

    async def check(env_id, digest):
        assert env_id > 0 and len(digest) == 64
        return Image()

    monkeypatch.setattr(runner.RunConnection, "check", check)


def test_add_check_change_and_delete_environment(admin, monkeypatch):
    env = _create(admin)
    path = f"{URL}/{env}"
    assert _rows(admin)[env]["check_result"] is None
    assert admin.post(URL, json={**BODY, "name": " device CHECKS "}).status_code == 409
    _runner(monkeypatch)
    checked = admin.post(f"{path}/check?revision=1")
    assert checked.status_code == 200 and checked.json()["ok"]
    row = _rows(admin)[env]
    assert row["check_result"]["ansible_core"] == "2.22.1"
    assert row["check_result"]["collections"] == ["ansible.utils==6.1.1"]
    assert row["checked_at"] and row["version"] == 1

    renamed = {**BODY, "name": "Night checks", "revision": 1}
    assert admin.put(path, json=renamed).status_code == 200
    assert _rows(admin)[env]["check_result"] == row["check_result"]
    assert admin.put(path, json=renamed).status_code == 409
    changed = {**renamed, "pins": {**PINS, "ansible_core": "2.21.1"}, "revision": 2}
    assert admin.put(path, json=changed).status_code == 200
    current = _rows(admin)[env]
    assert current["version"] == 2 and current["name"] == "Night checks"
    assert current["pins"] == changed["pins"] and current["digest"] != row["digest"]
    assert current["check_result"] is None and current["checked_at"] is None

    async def original_version():
        conn = await db.get_db(read_only=True)
        try:
            cursor = await conn.execute(
                "SELECT pins, check_result FROM ansible_environment_versions WHERE environment_id=? AND version=1",
                (env,),
            )
            saved = await cursor.fetchone()
            return json.loads(saved["pins"]), json.loads(saved["check_result"])
        finally:
            await conn.close()

    assert admin.raw.portal.call(original_version) == (PINS, row["check_result"])
    assert admin.delete(f"{path}?revision=2").status_code == 409
    assert admin.delete(f"{path}?revision=3").status_code == 200
    assert env not in _rows(admin)
    assert admin.post(f"{path}/check?revision=3").status_code == 404


def test_failed_check_is_recorded_with_actual_readings_and_can_be_retried(admin, monkeypatch):
    env = _create(admin)
    path = f"{URL}/{env}/check?revision=1"
    _runner(monkeypatch, "2.21.0")
    result = admin.post(path).json()
    assert not result["ok"] and result["ansible_core"] == "2.21.0"
    assert _rows(admin)[env]["check_result"] == result

    async def unavailable(*args):
        raise runner.BrokerUnavailable("private service detail")

    monkeypatch.setattr(runner.RunConnection, "check", unavailable)
    assert not admin.post(path).json()["ok"]
    row = _rows(admin)[env]
    assert "does not answer" in row["check_result"]["error"] and "private" not in str(row)
    assert "ansible_core" not in row["check_result"] and row["pins"] == PINS
    _runner(monkeypatch)
    assert admin.post(path).json()["ok"]


def test_exact_pins_do_not_mask_dependency_failures(admin, monkeypatch):
    env = _create(admin)
    path = f"{URL}/{env}/check?revision=1"
    _runner(monkeypatch, dependencies={"missing": ["urllib3"], "incompatible": ["certifi"], "unreadable": []})
    result = admin.post(path).json()
    assert not result["ok"]
    assert "Missing dependencies: urllib3" in result["error"]
    assert "Incompatible dependencies: certifi" in result["error"]
    assert result["ansible_core"] == PINS["ansible_core"] and result["collections"] == PINS["collections"]
    assert _rows(admin)[env]["check_result"] == result
    _runner(monkeypatch, dependencies={})
    assert not admin.post(path).json()["ok"]


@pytest.mark.parametrize("cookie", [False, True], ids=["token-only", "token-and-other-user-cookie"])
def test_audit_credits_the_authenticated_token_for_every_action(admin, monkeypatch, cookie):
    client = user_client(admin, "task-reader").raw
    if not cookie:
        client.cookies.clear()
    token = "test-ansible-settings-token"
    monkeypatch.setattr(app_module, "APP_API_TOKEN", token)
    client.headers["X-API-Token"] = token
    _runner(monkeypatch)
    env = _create(client)
    path = f"{URL}/{env}"
    assert client.put(path, json={**BODY, "name": "Updated", "revision": 1}).status_code == 200
    assert client.post(f"{path}/check?revision=2").json()["ok"]
    assert client.delete(f"{path}?revision=2").status_code == 200
    events = admin.raw.portal.call(db.get_audit_events, 100, "config")
    actions = [(e["action"], e["user"]) for e in events if e["action"].startswith("ansible_environment.")]
    assert actions == [(f"ansible_environment.{op}", API_TOKEN_USER) for op in ("delete", "check", "edit", "create")]


@pytest.mark.parametrize("field,value", [
    ("ansible_core", "latest"), ("ansible_core", "2.22.*"), ("ansible_core", "2.12.1"),
    ("collections", ["ansible.utils>=6"]), ("collections", ["utils==1.2.3"]),
    ("collections", ["ansible.utils==6.1.1", "ansible.utils==6.0.0"]),
    ("packages", ["--index-url https://example.com"]), ("packages", ["../local==1.0"]),
    ("packages", ["requests~=2.0"]), ("packages", ["requests==2.*"]),
    ("packages", ["some_lib==1.0", "Some-Lib==2.0"]), ("packages", ["ansible_core==2.22.1"]),
])
def test_only_exact_unambiguous_pins(admin, field, value):
    response = admin.post(URL, json={**BODY, "pins": {**PINS, field: value}})
    assert response.status_code == 422 and list(_rows(admin)) == [0]


def test_in_use_refusal_names_tasks_and_builtin_is_read_only(admin):
    env = _create(admin)
    task = admin.post("/api/playbooks", json={"name": "Read ports", "filename": "read_ports.yml", "type": "ansible"})
    assert task.status_code == 201, task.text
    builtin = _rows(admin)[0]
    assert "Read ports" in builtin["used_by"] and builtin["pins"]["collections"]
    assert admin.put(f"{URL}/0", json={**BODY, "revision": builtin["revision"]}).status_code == 409
    assert admin.delete(f"{URL}/0?revision={builtin['revision']}").status_code == 409

    path = f"/api/playbooks/{task.json()['id']}"
    editor = user_client(admin, features=["playbooks", "playbooks.write"])
    assert editor.put(path, json={"ansible_environment_id": env}).status_code == 403
    assert admin.get(path).json()["ansible_environment_id"] == 0
    assert admin.put(path, json={"ansible_environment_id": env}).status_code == 200
    assert admin.put(path, json={"description": "Read ports only"}).status_code == 200
    assert admin.get(path).json()["ansible_environment_id"] == env
    response = admin.delete(f"{URL}/{env}?revision=1")
    assert response.status_code == 409 and "Read ports" in response.text
    assert _rows(admin)[env]["used_by"] == ["Read ports"]


def test_interrupted_and_overlapping_checks_cannot_publish_against_new_pins(admin):
    env = _create(admin)
    call = admin.raw.portal.call
    first, _, old_token = call(db.start_ansible_check, env, 1)
    version, _, token = call(db.start_ansible_check, env, 1)
    with pytest.raises(db.AnsibleEnvironmentConflict):
        call(db.finish_ansible_check, env, first, old_token, {"ok": True})
    changed = {**BODY, "pins": {**PINS, "packages": []}, "revision": 1}
    assert admin.put(f"{URL}/{env}", json=changed).status_code == 200
    with pytest.raises(db.AnsibleEnvironmentConflict):
        call(db.finish_ansible_check, env, version, token, {"ok": True})
    assert _rows(admin)[env]["check_result"] is None


def test_only_admin_can_see_or_change_environments(admin):
    env = _create(admin)
    before = _rows(admin)
    user = user_client(admin, features=["jobs", "playbooks", "playbooks.write"])
    assert user.get(URL).status_code == 403
    assert user.post(URL, json={**BODY, "name": "Other"}).status_code == 403
    assert user.put(f"{URL}/{env}", json={**BODY, "revision": 1}).status_code == 403
    assert user.post(f"{URL}/{env}/check?revision=1").status_code == 403
    assert user.delete(f"{URL}/{env}?revision=1").status_code == 403
    assert _rows(admin) == before
    user.raw.cookies.clear()
    assert user.get(URL).status_code == 401
