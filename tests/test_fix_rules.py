"""Fix rule API: real saved jobs and scope, no device access or queue dispatch."""

from __future__ import annotations

import asyncio

import pytest
import routes.database as db
from netcontrol import fix_operations as ops
from routes.crypto import encrypt
from routes.runner import BasePlaybook, register_playbook
from starlette.testclient import TestClient
from templates.playbooks.netflow_enable import NetflowEnabler

from mcp_helpers import admin_client, user_client

API = "/api/fix-rules"
JOBS = "/api/saved-jobs"
WRITE = ["jobs", "jobs.write", "monitoring"]
MISSING = 2_000_000_000


@register_playbook
class _PortJob(BasePlaybook):
    filename = "fix_port_test.py"
    display_name = "Test port operation"
    description = "Test only"
    tags: list[str] = []
    parameters_schema = [
        {"name": "device_id", "type": "integer", "label": "Device", "min": 1, "required": True},
        {"name": "interface_index", "type": "integer", "label": "Port", "min": 1, "required": True},
        {"name": "profile", "type": "choice", "label": "Profile", "choices": ["lab", "edge"], "required": True},
    ]

    async def run(self, *args, **kwargs):
        raise AssertionError("A fix definition must never start a job")


PORT = ops.FixOperation(
    device_types=frozenset({"cisco_ios"}),
    alerts=frozenset({("status", "interface_critical_down"), ("threshold", "if_down")}),
    bindings={"device_id": "host_id", "interface_index": "interface_index"},
    check="port_profile",
    success="matches_and_up",
    validate_fixed=lambda inputs: None,
)


def _ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def env(monkeypatch, request):
    monkeypatch.setitem(ops.OPERATIONS, _PortJob, PORT)
    admin = admin_client(monkeypatch, request)
    owner = user_client(admin, "fix-owner", features=WRITE)

    async def seed():
        user = await db.get_user_by_username("fix-owner")
        group = await db.create_group("fix-lab")
        return {
            "group": group,
            "other": await db.create_group("fix-other"),
            "host": await db.add_host(group, "lab-edge", "192.0.2.40", address_confirmed=True),
            "reviewers": await db.create_access_group("fix-review", "", ["jobs", "jobs.approve", "monitoring"]),
            "cred": await db.create_credential("fix-personal", "lab", encrypt("example"), owner_id=user["id"]),
            "task": await db.create_playbook("fix-port", _PortJob.filename),
        }

    data = asyncio.run(seed())
    job = {
        "name": "Lab port",
        "playbook_id": data["task"],
        "credential_id": data["cred"],
        "commit": True,
        "inventory_group_id": data["group"],
        "prompt": {"targets": True, "inputs": list(PORT.bindings)},
        "inputs": {"device_id": 999, "interface_index": 888, "profile": "lab"},
        "visibility": "everyone",
    }
    saved = _ok(owner.post(JOBS, json=job), 201)
    body = {
        "name": "Restore lab port",
        "saved_job_id": saved["id"],
        "saved_job_version": saved["version"],
        "inventory_group_id": data["group"],
        "device_types": ["cisco_ios"],
        "trigger": {
            "kind": "alert",
            "alert_type": "status",
            "metric": "interface_critical_down",
            "minimum_severity": "critical",
            "alert_rule_id": None,
        },
        "input_bindings": PORT.bindings,
        "approver_group_ids": [data["reviewers"]],
        "verification": {"check": "port_profile", "success": "matches_and_up"},
        "require_change_window": True,
    }
    return {**data, "job": job, "body": body, "owner": owner, "admin": admin, "saved": f"{JOBS}/{saved['id']}"}


def _new(env, **over):
    made = _ok(env["owner"].post(API, json={**env["body"], **over}), 201)
    assert made["revision"] == 1 and made["enabled"] is False
    return f"{API}/{made['id']}"


def _switch(client, url, revision, enabled):
    return client.patch(url, json={"revision": revision, "enabled": enabled})


def _change_job(env, **over):
    values = {k: v for k, v in env["job"].items() if k != "credential_id"}
    _ok(env["owner"].put(env["saved"], json={**values, **over, "version": 1}))


def test_preview_round_trip_edit_disable_delete(env):
    owner, body = env["owner"], env["body"]
    count = len(asyncio.run(db.get_all_jobs()))
    preview = _ok(owner.post(API + "/preview", json=body))
    assert preview["inputs"] == {"device_id": env["host"], "interface_index": None, "profile": "••••••••"}
    assert _ok(owner.get(API)) == []
    url = _new(env)
    row = _ok(owner.get(url))
    assert {key: row[key] for key in body} == body
    assert row["owner_name"] == "fix-owner" and row["problem"] is None
    assert "credential_id" not in row
    assert _ok(owner.get(API)) == [row]
    assert _ok(_switch(owner, url, 1, True))["enabled"]
    edited = {**body, "name": "New policy", "approver_group_ids": [], "require_change_window": False}
    result = _ok(owner.put(url, json={**edited, "revision": 2}))
    assert result["revision"] == 3 and not result["enabled"]
    assert owner.put(url, json={**body, "revision": 2}).status_code == 409
    assert owner.delete(url + "?revision=2").status_code == 409
    assert _switch(owner, url, 2, True).status_code == 409
    assert _ok(owner.get(url))["name"] == edited["name"]
    assert _ok(_switch(owner, url, 3, True))["enabled"]
    assert not _ok(_switch(owner, url, 4, False))["enabled"]
    _ok(owner.delete(url + "?revision=5"))
    assert owner.get(url).status_code == 404 and _ok(owner.get(API)) == []
    assert len(asyncio.run(db.get_all_jobs())) == count


def test_refuse_unsafe_fields_and_impossible_matches(env):
    owner, body = env["owner"], env["body"]
    url = _new(env)
    original = _ok(owner.get(url))
    for change in (
        {"name": ""},
        {"name": "bad\nname"},
        {"name": "a" * 81},
        {"owner_id": 1},
        {"enabled": True},
        {"credential_id": env["cred"]},
        {"saved_job_id": True},
        {"saved_job_version": 0},
        {"inventory_group_id": env["other"]},
        {"device_types": []},
        {"device_types": ["cisco_ios", "arista_eos"]},
        {"approver_group_ids": [MISSING]},
        {"approver_group_ids": [env["reviewers"]] * 2},
        {"require_change_window": "yes"},
        {"verification": {"check": "port_profile", "success": "any"}},
        {"verification": {"check": "command", "success": "matches_and_up"}},
        {"input_bindings": {}},
        {"input_bindings": {"interface_index": "host_id", "device_id": "interface_index"}},
        {"input_bindings": {**PORT.bindings, "profile": "host_id"}},
        *(
            {"trigger": {**body["trigger"], key: value}}
            for key, value in (
                ("alert_type", "recovery"),
                ("metric", "interface_down"),
                ("minimum_severity", "urgent"),
                ("runbook_id", 1),
                ("kind", "anything"),
                ("metric", "*"),
            )
        ),
    ):
        refused = owner.put(url, json={**body, "revision": 1, **change})
        assert refused.status_code == 422 and refused.json()["error"]["message"], refused.text
    for unsafe in (
        "message",
        "if_name",
        "finding_text",
        "{{secret.key}}",
        "host_id\nreload",
        "7; reload",
        "host_id extra",
        "7\\1",
        "$(id)",
        "7",
        True,
        -1,
        None,
    ):
        with pytest.raises(ValueError):
            ops.bind_inputs(PORT, host_id=env["host"], interface_index=unsafe)
        for bindings in ({**PORT.bindings, "interface_index": unsafe}, {str(unsafe): "host_id"}):
            response = owner.post(API, json={**body, "input_bindings": bindings})
            assert response.status_code == 422, response.text
    assert _ok(owner.get(url)) == original and _ok(owner.get(API)) == [original]


def test_exact_alert_rule_scope_metric_severity_and_target(env):
    owner = env["owner"]
    rule = asyncio.run(db.create_alert_rule("Port down", "if_down", severity="warning", host_id=env["host"]))
    trigger = {"kind": "alert", "alert_type": "threshold", "metric": "if_down", "alert_rule_id": rule}
    url = _new(env, trigger=trigger)
    assert _ok(owner.get(url))["trigger"]["alert_rule_id"] == rule
    for change in ({"minimum_severity": "critical"}, {"metric": "cpu"}, {"alert_type": "status"}):
        response = owner.post(API, json={**env["body"], "trigger": {**trigger, **change}})
        assert response.status_code == 422
    asyncio.run(db.update_alert_rule(rule, host_id=None, group_id=env["other"]))
    assert _switch(owner, url, 1, True).status_code == 422
    asyncio.run(db.update_alert_rule(rule, enabled=0))
    assert _switch(owner, url, 1, True).status_code == 409
    assert owner.post(API, json={**env["body"], "trigger": {**trigger, "alert_rule_id": MISSING}}).status_code == 404


def test_interface_severity_must_be_reachable_at_raise(env, monkeypatch):
    from netcontrol.routes import state

    owner = env["owner"]
    rule = asyncio.run(
        db.create_alert_rule(
            "Port down", "if_down", severity="critical", escalate_after_minutes=5, escalate_to="critical"
        )
    )
    trigger = {**env["body"]["trigger"], "alert_type": "threshold", "metric": "if_down", "alert_rule_id": rule}
    url = _new(env, trigger=trigger)
    asyncio.run(db.update_alert_rule(rule, severity="warning"))
    for enabled in (False, True):
        # A timed escalation is not a new occurrence, even when enabled.
        monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_enabled", enabled)
        for path in (API + "/preview", API):
            refused = owner.post(path, json={**env["body"], "trigger": trigger})
            assert refused.status_code == 422 and "severity" in refused.json()["error"]["message"]
        assert _switch(owner, url, 1, True).status_code == 422
    assert not _ok(owner.get(url))["enabled"]
    _new(env, trigger={**trigger, "minimum_severity": "warning"})
    asyncio.run(db.update_alert_rule(rule, severity="critical"))
    assert _ok(_switch(owner, url, 1, True))["enabled"]


def test_rule_moved_out_of_scope_is_hidden_even_on_a_stale_write(env):
    caller = user_client(env["admin"], "fix-scoped", features=WRITE, write_groups=[env["group"]])
    rule = asyncio.run(db.create_alert_rule("Edge", "if_down", group_id=env["group"]))
    trigger = {"kind": "alert", "alert_type": "threshold", "metric": "if_down", "alert_rule_id": rule}
    url = _new(env, trigger=trigger)
    assert _ok(caller.get(url))["trigger"]["alert_rule_id"] == rule
    asyncio.run(db.update_alert_rule(rule, group_id=env["other"]))
    assert _ok(caller.get(API)) == []
    assert caller.get(url).json() == caller.get(f"{API}/{MISSING}").json()
    assert caller.post(API, json={**env["body"], "trigger": trigger}).status_code == 404
    assert _switch(caller, url, 99, False).status_code == 404
    assert _ok(env["owner"].get(url))["revision"] == 1


def test_saved_job_changed_deleted_and_repaired(env):
    owner = env["owner"]
    url = _new(env)
    _ok(_switch(owner, url, 1, True))
    _change_job(env, name="Revised")
    assert owner.post(API, json=env["body"]).status_code == 409
    row = _ok(owner.get(url))
    assert not row["enabled"] and "changed" in row["problem"]
    _ok(owner.delete(env["saved"]))
    assert owner.post(API, json=env["body"]).status_code == 404
    assert "deleted" in _ok(owner.get(url))["problem"]
    assert _switch(owner, url, 2, True).status_code == 409
    _ok(_switch(owner, url, 2, False))
    new = _ok(owner.post(JOBS, json=env["job"]), 201)
    _ok(owner.put(url, json={**env["body"], "revision": 3, "saved_job_id": new["id"]}))
    assert _ok(owner.get(url))["problem"] is None


def test_relinked_task_requires_explicit_review_and_enable(env):
    owner, body = env["owner"], env["body"]
    url = _new(env)
    _ok(_switch(owner, url, 1, True))
    # Include any copy registered during startup so the relink is unambiguous.
    for task in asyncio.run(db.get_all_playbooks()):
        if task["filename"] == _PortJob.filename:
            asyncio.run(db.delete_playbook(task["id"]))
    assert "deleted" in _ok(owner.get(url))["problem"]
    replacement = asyncio.run(db.create_playbook("Replacement port task", _PortJob.filename))
    saved = next(job for job in _ok(owner.get(JOBS)) if job["id"] == body["saved_job_id"])
    assert saved["playbook_id"] == replacement and saved["version"] == body["saved_job_version"]
    row = _ok(owner.get(url))
    assert not row["enabled"] and "task changed" in row["problem"]
    assert _ok(owner.get(API)) == [row]
    assert _switch(owner, url, 2, True).status_code == 409
    rights = {"commit": {"roles": ["admin"], "groups": []}}
    asyncio.run(db.update_playbook(replacement, permissions=rights))
    assert owner.put(url, json={**body, "revision": 2}).status_code == 403
    asyncio.run(db.update_playbook(replacement, permissions={}))
    assert not _ok(owner.put(url, json={**body, "revision": 2}))["enabled"]
    assert _ok(_switch(owner, url, 3, True))["enabled"]


def test_no_credential_fallback_or_replacement(env, monkeypatch):
    from netcontrol.routes import state

    owner = env["owner"]
    url = _new(env)
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", env["cred"])
    _ok(owner.put(env["saved"] + "/credential", json={"credential_id": None}))
    assert owner.post(API, json=env["body"]).status_code == 422
    user = asyncio.run(db.get_user_by_username("fix-owner"))
    replacement = asyncio.run(db.create_credential("another", "lab", encrypt("example"), owner_id=user["id"]))
    _ok(owner.put(env["saved"] + "/credential", json={"credential_id": replacement}))
    assert _switch(owner, url, 1, True).status_code == 409
    assert not _ok(owner.get(url))["enabled"]


def test_lost_dependencies_do_not_revive_or_widen_a_rule(env):
    owner = env["owner"]
    url = _new(env)
    _ok(_switch(owner, url, 1, True))
    _ok(owner.put(env["saved"] + "/credential", json={"credential_id": None}))
    _ok(owner.put(env["saved"] + "/credential", json={"credential_id": env["cred"]}))
    row = _ok(owner.get(url))
    assert not row["enabled"] and row["revision"] == 3
    _ok(_switch(owner, url, 3, True))
    asyncio.run(db.delete_access_group(env["reviewers"]))
    row = _ok(owner.get(url))
    assert not row["enabled"] and row["approver_group_ids"] == [env["reviewers"]]
    assert _switch(owner, url, 4, True).status_code == 409


def test_only_reviewed_live_job_with_declared_prompt_inputs(env, monkeypatch):
    owner, body = env["owner"], env["body"]
    monkeypatch.delitem(ops.OPERATIONS, _PortJob)
    assert "reviewed" in owner.post(API, json=body).json()["error"]["message"]
    monkeypatch.setitem(ops.OPERATIONS, _PortJob, PORT)
    for version, change in enumerate(
        (
            {"prompt": {"targets": True, "inputs": ["device_id"]}},
            {"commit": False},
            {"prompt": {"inputs": list(PORT.bindings)}},
            {"ad_hoc_ips": ["192.0.2.80"]},
        ),
        start=1,
    ):
        values = {k: v for k, v in env["job"].items() if k != "credential_id"}
        _ok(owner.put(env["saved"], json={**values, **change, "version": version}))
        assert owner.post(API, json={**body, "saved_job_version": version + 1}).status_code == 422
    asyncio.run(db.update_playbook(env["task"], input_schema=[{"name": "device_id", "type": "string"}]))
    assert "inputs" in owner.post(API, json={**body, "saved_job_version": 5}).json()["error"]["message"]


def test_fixed_host_and_commit_rights_rechecked(env):
    owner = env["owner"]
    _change_job(env, inventory_group_id=None, host_ids=[env["host"]], prompt={"inputs": list(PORT.bindings)})
    url = _new(env, saved_job_version=2)
    rights = {"commit": {"roles": ["admin"], "groups": []}}
    asyncio.run(db.update_playbook(env["task"], permissions=rights))
    assert _switch(owner, url, 1, True).status_code == 403
    asyncio.run(db.remove_host(env["host"]))
    assert _switch(owner, url, 1, True).status_code == 422


def test_permissions_scope_and_admin_stop(env, monkeypatch):
    import netcontrol.app as app

    admin, owner = env["admin"], env["owner"]
    url = _new(env)
    _ok(_switch(owner, url, 1, True))
    reader = user_client(admin, "fix-reader", features=["jobs", "monitoring"])
    assert _ok(reader.get(url))["enabled"]
    assert _switch(reader, url, 2, False).status_code == 403
    assert reader.post(API, json=env["body"]).status_code == 403
    assert owner.raw.patch(url, json={"revision": 2, "enabled": False}).status_code == 403
    assert user_client(admin, "fix-no-jobs", features=["monitoring"]).get(API).status_code == 403
    for hidden in (
        user_client(admin, "fix-hidden", features=WRITE, write_groups=[env["other"]]),
        user_client(admin, "fix-no-alerts", features=["jobs", "jobs.write"]),
    ):
        assert _ok(hidden.get(API)) == []
        assert hidden.get(url).status_code == 404
        assert hidden.get(url).json() == hidden.get(f"{API}/{MISSING}").json()
        assert _switch(hidden, url, 1, True).status_code == 404
        assert hidden.delete(url + "?revision=2").status_code == 404
    limited = user_client(admin, "fix-no-write", features=WRITE, read_groups=[env["group"]])
    assert limited.post(API, json=env["body"]).status_code == 403
    mate = user_client(admin, "fix-mate", features=WRITE)
    for client in (mate, admin):
        assert client.put(url, json={**env["body"], "revision": 2}).status_code == 403
        assert client.delete(url + "?revision=2").status_code == 403
        assert _switch(client, url, 2, True).status_code == 403
    assert _switch(mate, url, 2, False).status_code == 403
    assert _ok(owner.get(url))["enabled"]
    _ok(_switch(admin, url, 2, False))
    assert not _ok(owner.get(url))["enabled"]
    _change_job(env, visibility="private")
    assert _ok(mate.get(API)) == [] and mate.get(url).status_code == 404
    assert mate.post(API, json=env["body"]).status_code == 404
    anonymous = TestClient(app.app)
    assert anonymous.get(API).status_code == 401
    monkeypatch.setattr(app, "APP_API_TOKEN", "test-fixes")
    assert anonymous.post(API, headers={"X-API-Token": "test-fixes"}, json=env["body"]).status_code == 403


@pytest.fixture
def export_job(env, monkeypatch):
    monkeypatch.setattr(ops.netflow_enable, "NETMIKO_AVAILABLE", True)
    owner = env["owner"]
    task = asyncio.run(db.create_playbook("Lab flow export", NetflowEnabler.filename))
    job = {
        **env["job"],
        "playbook_id": task,
        "name": "Lab export",
        "prompt": {"targets": True, "inputs": ["device_id"]},
        "inputs": {"collector_ip": "192.0.2.1", "interfaces": ["GigabitEthernet1/0/7"]},
    }
    saved = _ok(owner.post(JOBS, json=job), 201)
    return {
        "saved_job_id": saved["id"],
        "input_bindings": {"device_id": "host_id"},
        "verification": {"check": "netflow_export", "success": "exporting"},
    }


def test_interface_alert_requires_effective_full_monitoring(env, export_job):
    owner, group = env["owner"], env["group"]
    trigger = {"kind": "alert", "alert_type": "threshold", "metric": "if_utilization_pct"}
    body = {**env["body"], **export_job, "trigger": trigger}
    url = _new(env, **export_job, trigger=trigger)
    for mode in ("off", "ping", "source"):
        asyncio.run(db.set_group_monitoring_mode(group, mode))
        for path in (API + "/preview", API):
            refused = owner.post(path, json=body)
            assert refused.status_code == 422 and "full monitoring" in refused.json()["error"]["message"]
        assert _switch(owner, url, 1, True).status_code == 422
    asyncio.run(db.set_group_monitoring_mode(group, "full"))
    asyncio.run(db.set_hosts_monitoring_mode([env["host"]], "ping"))
    assert _switch(owner, url, 1, True).status_code == 422
    other = asyncio.run(db.add_host(group, "lab-second", "192.0.2.41", address_confirmed=True))
    asyncio.run(db.set_group_monitoring_mode(group, "off"))
    asyncio.run(db.set_hosts_monitoring_mode([other], "full"))
    assert _ok(owner.post(API + "/preview", json=body))["example_host_id"] == other
    assert _ok(_switch(owner, url, 1, True))["enabled"]


def _busy_trigger(owner, *, ping_first=False):
    steps = [
        {
            "kind": "poll",
            "label": "Check CPU",
            "params": {"metric": "cpu_percent", "operator": ">=", "expected": 90},
            "on_pass": "finish:busy",
        }
    ]
    if ping_first:
        steps.insert(0, {"kind": "ping", "label": "Ping", "params": {"target": "device"}, "on_fail": "finish:busy"})
    book = _ok(
        owner.post(
            "/api/diagnosis/runbooks",
            json={
                "name": "Check device load",
                "device_types": ["cisco_ios"],
                "findings": {"busy": "Device busy"},
                "steps": steps,
            },
        ),
        201,
    )
    return {
        "kind": "diagnosis",
        "runbook_id": book["id"],
        "runbook_version": book["version"],
        "finding_code": "busy",
    }


def test_poll_finding_requires_a_monitored_target(env, export_job):
    owner, group = env["owner"], env["group"]
    trigger = _busy_trigger(owner)
    body = {**env["body"], **export_job, "trigger": trigger}
    url = _new(env, **export_job, trigger=trigger)
    asyncio.run(db.set_group_monitoring_mode(group, "off"))
    for path in (API + "/preview", API):
        refused = owner.post(path, json=body)
        assert refused.status_code == 422 and "monitoring" in refused.json()["error"]["message"]
    assert _switch(owner, url, 1, True).status_code == 422
    assert not _ok(owner.get(url))["enabled"]

    other = asyncio.run(db.add_host(group, "lab-second", "192.0.2.41", address_confirmed=True))
    asyncio.run(db.set_hosts_monitoring_mode([other], "full"))
    assert _ok(owner.post(API + "/preview", json=body))["example_host_id"] == other
    assert _ok(_switch(owner, url, 1, True))["enabled"]


def test_ping_path_to_same_finding_still_works_with_monitoring_off(env, export_job):
    owner = env["owner"]
    trigger = _busy_trigger(owner, ping_first=True)
    asyncio.run(db.set_hosts_monitoring_mode([env["host"]], "off"))
    body = {**env["body"], **export_job, "trigger": trigger}
    assert _ok(owner.post(API + "/preview", json=body))["example_host_id"] == env["host"]
    url = _new(env, **export_job, trigger=trigger)
    assert _ok(_switch(owner, url, 1, True))["enabled"]


def test_show_finding_requires_a_readable_pass_on_selected_device(env, export_job, monkeypatch):
    from netcontrol import diagnosis_runner

    owner = env["owner"]

    def definition(command):
        step = {
            "kind": "show",
            "label": "Read device",
            "params": {"commands": [command]},
            "on_fail": "finish:missing",
            "on_pass": "finish:read",
        }
        book = _ok(
            owner.post(
                "/api/diagnosis/runbooks",
                json={
                    "name": f"Read {command}",
                    "device_types": ["cisco_ios", "juniper_junos"],
                    "findings": {"missing": "Missing", "read": "Read successfully"},
                    "steps": [step],
                },
            ),
            201,
        )
        trigger = {
            "kind": "diagnosis",
            "runbook_id": book["id"],
            "runbook_version": book["version"],
            "finding_code": "read",
        }
        return {**env["body"], **export_job, "trigger": trigger}

    # Allowed on the runbook's Juniper type, never on the fix's IOS type.
    unsupported = definition("show chassis alarms")
    body = definition("show version")
    impossible = {**body, "trigger": {**body["trigger"], "finding_code": "missing"}}
    for path in (API + "/preview", API):
        for invalid in (unsupported, impossible):
            refused = owner.post(path, json=invalid)
            assert refused.status_code == 422 and "reachable" in refused.json()["error"]["message"]
    _ok(owner.post(API + "/preview", json=body))
    url = _new(env, **export_job, trigger=body["trigger"])
    with monkeypatch.context() as context:
        context.setattr(diagnosis_runner, "supports_cli", lambda device_type: False)
        assert _switch(owner, url, 1, True).status_code == 422
    assert _ok(_switch(owner, url, 1, True))["enabled"]


def test_real_operation_and_diagnosis_trigger(env, export_job, monkeypatch):
    owner, values = env["owner"], export_job
    alert = {"kind": "alert", "alert_type": "threshold", "metric": "if_utilization_pct"}
    monkeypatch.setattr(ops.netflow_enable, "NETMIKO_AVAILABLE", False)
    assert owner.post(API, json={**env["body"], **values, "trigger": alert}).status_code == 422
    monkeypatch.setattr(ops.netflow_enable, "NETMIKO_AVAILABLE", True)
    _new(env, **values, trigger=alert)
    book = _ok(
        owner.post(
            "/api/diagnosis/runbooks",
            json={
                "name": "Check exporter",
                "device_types": ["cisco_ios"],
                "findings": {"missing": "Exporter missing", "unread": "No reading"},
                "steps": [
                    {
                        "kind": "ping",
                        "label": "Check reachability",
                        "params": {"target": "device"},
                        "on_fail": "finish:missing",
                        "on_not_read": "finish:unread",
                    }
                ],
            },
        ),
        201,
    )
    trigger = {
        "kind": "diagnosis",
        "runbook_id": book["id"],
        "runbook_version": book["version"],
        "finding_code": "missing",
    }
    url = _new(env, **values, trigger=trigger)
    assert _ok(owner.get(url))["trigger"] == trigger
    assert owner.post(API, json={**env["body"], "trigger": trigger}).status_code == 422
    for change, status in (
        ({"runbook_id": MISSING}, 404),
        ({"runbook_version": 42}, 409),
        ({"finding_code": "inconclusive"}, 422),
        ({"finding_code": "unread"}, 422),
        ({"finding_code": "unknown"}, 422),
    ):
        assert owner.post(API, json={**env["body"], **values, "trigger": {**trigger, **change}}).status_code == status
    for bad in (
        "GigabitEthernet1/0/7;reload",
        "GigabitEthernet1/0/7\nreload",
        "GigabitEthernet1/999",
        "GigabitEthernet01/0/7",
        "{{port}}",
        "Gi1/0/7 extra",
    ):
        with pytest.raises(ValueError):
            ops.OPERATIONS[NetflowEnabler].validate_fixed(
                {"collector_ip": "192.0.2.1", "sampling_rate": 1, "interfaces": [bad]}
            )


@pytest.mark.asyncio
async def test_bound_device_refuses_retargeting_before_connecting():
    task = NetflowEnabler()
    task.parameters = {"device_id": 41, "collector_ip": "192.0.2.5"}
    for hosts in ([{"id": 42}], [{"id": 41}, {"id": 42}], [{"ip_address": "192.0.2.7"}]):
        events = [event async for event in task.run(hosts, {}, dry_run=True)]
        assert len(events) == 1 and "expected inventory device" in events[0].message
