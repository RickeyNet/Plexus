"""Fix rules, review and guarded queue claims with no device access."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import asyncpg
import httpx
import pytest
import routes.database as db
from netcontrol import fix_execution, fix_matcher, fix_operations as ops, interface_rules, ipsec_health, snmp_health
from netcontrol.routes import jobs, monitoring
from routes.crypto import encrypt
from routes.runner import BasePlaybook, register_playbook
from starlette.testclient import TestClient
from templates.playbooks import _common
from templates.playbooks.netflow_enable import NetflowEnabler

import pg_raw
import snmp_health_fakes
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


def test_fix_activation_requires_installed_recovery(monkeypatch, request):
    assert ops.recovery_available({"check": "netflow_export", "success": "exporting"})
    monkeypatch.setattr(ops, "RECOVERY_CHECKS", frozenset())
    admin = admin_client(monkeypatch, request)
    control = _ok(admin.get(API + "/control"))
    assert not control["enabled"] and not control["recovery_available"]
    assert admin.put(API + "/control", json={"enabled": True}).status_code == 409
    assert _ok(admin.get(API + "/control")) == control
    assert not _ok(admin.put(API + "/control", json={"enabled": False}))["enabled"]


@pytest.fixture
def env(monkeypatch, request):
    # Drive the matcher one pass at a time, including with two servers.
    async def idle():
        await asyncio.Event().wait()

    monkeypatch.setattr("netcontrol.app.fix_match_loop", idle)
    monkeypatch.setitem(ops.OPERATIONS, _PortJob, PORT)
    monkeypatch.setattr(ops, "RECOVERY_CHECKS", frozenset((op.check, op.success) for op in ops.OPERATIONS.values()))
    monkeypatch.setattr(ops, "trusted_keys", lambda address: ["lab-key"])
    admin = admin_client(monkeypatch, request)
    assert not _ok(admin.get(API + "/control"))["enabled"]
    assert _ok(admin.put(API + "/control", json={"enabled": True}))["enabled"]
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


def _busy_trigger(owner, *, ping_first=False, on_alerts=()):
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
                "on_alerts": list(on_alerts),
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


INBOX = API + "/proposals/pending"
REVIEW = ["jobs", "jobs.approve", "monitoring"]
PORT_NAME = "GigabitEthernet1/0/7"
TRAFFIC = {"kind": "alert", "alert_type": "threshold", "metric": "if_utilization_pct"}
CPU_OID = "1.3.6.1.4.1.9.9.109.1.1.1.1.8"


@pytest.fixture
def reviewer(env, monkeypatch):
    async def hold():
        pass

    monkeypatch.setattr(jobs, "kick_job_queue", hold)
    return user_client(env["admin"], "lab-reviewer", features=REVIEW)


@pytest.fixture
def proposal(env, export_job, reviewer):
    rule = _enable(env, **export_job, trigger=TRAFFIC, approver_group_ids=[], require_change_window=False)
    alert = asyncio.run(db.create_monitoring_alert(env["host"], None, "threshold", TRAFFIC["metric"], "high"))
    assert asyncio.run(fix_matcher.match_pass()) == 1
    [p] = _ok(reviewer.get(INBOX))
    assert p["alert_id"] == alert
    return {**p, "reviewer": reviewer, "rule": rule, "path": f"{API}/proposals/{p['id']}"}


def _decide(p, decision="approve", *, client=None, **fields):
    return (client or p["reviewer"]).post(
        p["path"] + "/decision", json={"decision": decision, "revision": p["revision"], **fields},
    )


async def _claim(job_id):
    job = await db.get_job(job_id)
    hosts = await jobs._resolve_job_hosts(job)
    return await fix_execution.start(job, NetflowEnabler, hosts, {}, jobs._stored_params(job["parameters"]))


@pytest.mark.parametrize("stage", ["approval", "start", "write"])
def test_fix_missing_recovery_blocks_live_work(proposal, monkeypatch, stage):
    job_id = _ok(_decide(proposal))["job_id"] if stage != "approval" else None
    guard = asyncio.run(_claim(job_id)) if stage == "write" else None
    # Another operation being ready cannot authorize this one.
    monkeypatch.setattr(ops, "RECOVERY_CHECKS", frozenset({(PORT.check, PORT.success)}))
    if stage == "approval":
        assert _decide(proposal).status_code == 409
        assert not asyncio.run(db.get_all_jobs())
    elif stage == "start":
        assert not asyncio.run(_claim(job_id))
        assert asyncio.run(db.get_job(job_id))["status"] == "cancelled"
    else:
        with pytest.raises(RuntimeError, match="Inspect"):
            asyncio.run(guard.before_write())


def test_fix_silence_withdraws_approval_while_waiting(env, proposal):
    job_id = _ok(_decide(proposal))["job_id"]
    assert _ok(proposal["reviewer"].get(INBOX)) == []
    asyncio.run(fix_matcher.match_pass())
    assert asyncio.run(db.get_job(job_id))["status"] == "queued"
    silence = asyncio.run(db.create_alert_suppression("Lab work", "2099-01-01 00:00:00", host_id=env["host"]))
    asyncio.run(fix_matcher.match_pass())
    asyncio.run(db.delete_alert_suppression(silence))
    assert asyncio.run(db.get_job(job_id))["status"] == "cancelled"
    assert not asyncio.run(_claim(job_id))
    assert _decide(proposal).status_code == 409


def test_fix_inspection_after_saved_job_deletion(env, proposal):
    admin = env["admin"]
    job_id = _ok(_decide(proposal))["job_id"]
    guard = asyncio.run(_claim(job_id))
    assert guard and asyncio.run(db.fix_capacity_full(1))
    _ok(env["owner"].delete(f"{JOBS}/{proposal['saved_job_id']}"))
    assert _decide(proposal, "inspected", client=admin).status_code == 409
    asyncio.run(pg_raw.execute(
        "UPDATE fix_proposals SET heartbeat_at = NOW() - INTERVAL '2 minutes' WHERE id = $1", proposal["id"],
    ))
    asyncio.run(db.reconcile_fixes())
    assert proposal["reviewer"].get(API + "/control").status_code == 403
    assert _decide(proposal, "inspected").status_code == 403
    [lost] = _ok(admin.get(API + "/control"))["interrupted"]
    assert lost["job_id"] == job_id and lost["id"] == proposal["id"] and lost["ip_address"] == "192.0.2.40"
    assert _decide(proposal, "inspected", client=admin, revision=lost["revision"] + 1).status_code == 409
    assert asyncio.run(db.fix_capacity_full(1))
    _ok(_decide(proposal, "inspected", client=admin))
    assert not _ok(admin.get(API + "/control"))["interrupted"]
    assert not asyncio.run(db.fix_capacity_full(1))
    assert asyncio.run(db.get_job(job_id))["end_reason"] == "interrupted"
    assert _decide(proposal, "inspected", client=admin).status_code == 409
    audits = asyncio.run(db.get_audit_events(category="jobs", user="admin"))
    assert [a["action"] for a in audits if a["action"] == "fix.inspected" and f"job={job_id}" in a["detail"]] == ["fix.inspected"]
    with pytest.raises(RuntimeError):
        asyncio.run(guard.before_write())


@pytest.mark.parametrize("insert_first", [True, False])
def test_fix_standalone_claim_serializes_diagnosis_creation(env, export_job, reviewer, monkeypatch, insert_first):
    trigger = _busy_trigger(env["owner"])
    _enable(env, **export_job, trigger=trigger, approver_group_ids=[], require_change_window=False)
    book = asyncio.run(db.get_diagnosis_runbook(trigger["runbook_id"]))
    host = {"id": env["host"]}
    run = asyncio.run(db.create_diagnosis_run(book, host, started_by=""))
    assert asyncio.run(db.finish_diagnosis_step(run, 1, "pass", "sample"))
    assert asyncio.run(db.finish_diagnosis_run(run, "finished", "busy", "Device busy"))
    assert asyncio.run(fix_matcher.match_pass()) == 1
    [p] = _ok(reviewer.get(INBOX))
    job_id = _ok(_decide({**p, "reviewer": reviewer, "path": f"{API}/proposals/{p['id']}"}))["job_id"]

    async def probe(*args):
        if insert_first:
            assert await db.create_diagnosis_run(book, host, started_by="")
        return True

    monkeypatch.setattr(fix_execution, "_confirm_fault", probe)
    if insert_first:
        assert not asyncio.run(_claim(job_id))
        assert asyncio.run(db.get_job(job_id))["status"] == "cancelled"
        return

    async def race():
        ready = asyncio.Event()

        async def insert_on_other_server():
            await ready.wait()
            conn = await db.get_db()
            try:
                await conn.execute("SET LOCAL lock_timeout = '1s'")
                with pytest.raises(asyncpg.LockNotAvailableError):
                    await db.create_diagnosis_run(book, host, started_by="")
            finally:
                await conn.close()

        other = asyncio.create_task(insert_on_other_server())
        claim = db.claim_fix_job

        async def between_check_and_claim(conn, row):
            ready.set()
            await other
            return await claim(conn, row)

        monkeypatch.setattr(db, "claim_fix_job", between_check_and_claim)
        guard = await _claim(job_id)
        assert guard and await db.create_diagnosis_run(book, host, started_by="")
        with pytest.raises(RuntimeError):
            await guard.before_write()

    asyncio.run(race())


def test_fix_approve_queue_once_and_guard_writes(env, proposal, monkeypatch):
    p = proposal
    assert _decide(p, revision=p["revision"] + 1).status_code == 409
    assert _decide(p, inputs={"device_id": 77}).status_code == 422
    job_id = _ok(_decide(p, comment="private text"))["job_id"]
    job = asyncio.run(db.get_job(job_id))
    assert job["status"] == "queued" and job["approval_status"] == "approved"
    assert job["fix_proposal_id"] == p["id"] and job["saved_job_id"] == p["saved_job_id"]
    assert job["credential_id"] == env["cred"] and job["launched_by"] == "fix-owner"
    assert job["approved_by"] == "lab-reviewer" and "private text" not in str(job)
    assert jobs._stored_params(job["parameters"]) == p["inputs"] and job["dry_run"] == 0
    assert _ok(env["owner"].get(p["path"]))["alert_id"] == p["alert_id"]
    assert _decide(p).status_code == 409
    assert not asyncio.run(db.start_job(job_id))
    assert env["owner"].post(f"/api/jobs/{job_id}/cancel").status_code == 409
    started = []

    async def run(self, *args):
        await self.before_write()
        started.append(self)

    async def dispatch():
        queued = await db.get_job(job_id)
        await jobs._start_queued_job(queued)
        await asyncio.gather(*list(jobs._running_job_tasks.values()))
        await jobs._start_queued_job(queued)
        assert job_id not in await db.reap_orphaned_running_jobs()

    monkeypatch.setattr(fix_execution.FixRunner, "run", run)
    asyncio.run(dispatch())
    assert len(started) == 1
    assert _ok(p["reviewer"].get(p["path"]))["state"] == "running"
    _ok(env["admin"].put(API + "/control", json={"enabled": False}))
    with pytest.raises(RuntimeError, match="Inspect"):
        asyncio.run(started[0].before_write())
    assert not asyncio.run(_claim(job_id))


def test_fix_deny_and_hidden_replay(env, proposal):
    p = proposal
    other = user_client(env["admin"], "hidden-fix", features=REVIEW, write_groups=[env["other"]])
    reader = user_client(env["admin"], "read-fix", features=REVIEW, read_groups=[env["group"]])
    assert _decide(p, client=other).status_code == 404
    assert _decide(p, client=reader).status_code == 403
    assert _decide(p, client=env["owner"]).status_code == 403
    assert _ok(_decide(p, "deny"))["job_id"] is None
    assert _decide(p, client=other).status_code == 404
    assert other.get(p["path"]).status_code == 404
    assert _decide(p).status_code == 409
    assert _ok(p["reviewer"].get(p["path"]))["state"] == "denied"
    assert not asyncio.run(db.get_all_jobs())


def test_fix_simultaneous_approvals(env, proposal):
    other = user_client(env["admin"], "lab-reviewer-two", features=REVIEW)

    async def race():
        transport = httpx.ASGITransport(app=other.raw.app)

        async def decide(client):
            async with httpx.AsyncClient(
                transport=transport, base_url=str(client.raw.base_url), cookies=client.raw.cookies.jar,
            ) as http:
                return await http.post(
                    proposal["path"] + "/decision", headers={"X-CSRF-Token": client._csrf},
                    json={"revision": proposal["revision"], "decision": "approve"},
                )

        return await asyncio.gather(decide(proposal["reviewer"]), decide(other))

    assert sorted(r.status_code for r in asyncio.run(race())) == [200, 409]
    [job] = asyncio.run(db.get_all_jobs())
    decision = _ok(other.get(proposal["path"]))
    assert decision["job_id"] == job["id"] and decision["decided_by"] == job["approved_by"]


@pytest.mark.parametrize("change", [
    "ended", "input", "device", "reviewer", "owner", "limit", "window", "disable", "stop", "expiry",
    "credential", "library", "host_key", "version", "suppressed",
])
def test_fix_invalidated_in_queue(env, proposal, change, monkeypatch):
    p = proposal
    job_id = _ok(_decide(p))["job_id"]
    if change == "ended":
        asyncio.run(db.acknowledge_monitoring_alert(p["alert_id"], "operator"))
    elif change == "input":
        asyncio.run(pg_raw.execute("UPDATE jobs SET parameters = '{}' WHERE id = $1", job_id))
    elif change == "device":
        asyncio.run(db.update_host_serial(env["host"], "REPLACED"))
    elif change == "library":
        monkeypatch.setattr(ops.netflow_enable, "NETMIKO_AVAILABLE", False)
    elif change == "host_key":
        monkeypatch.setattr(ops, "trusted_keys", lambda address: ["different-key"])
    elif change == "credential":
        asyncio.run(pg_raw.execute("DELETE FROM saved_job_credentials WHERE saved_job_id = $1", p["saved_job_id"]))
    elif change == "version":
        asyncio.run(pg_raw.execute("UPDATE saved_jobs SET version = version + 1 WHERE id = $1", p["saved_job_id"]))
    elif change == "suppressed":
        asyncio.run(db.create_alert_suppression("Lab work", "2099-01-01 00:00:00", host_id=env["host"]))
    elif change in ("owner", "reviewer"):
        user = asyncio.run(db.get_user_by_username("fix-owner" if change == "owner" else "lab-reviewer"))
        asyncio.run(db.set_user_groups(user["id"], []))
    elif change == "limit":
        _previous_start(env["host"])
    elif change == "window":
        _closed_window(env)
    elif change == "disable":
        _ok(_switch(env["owner"], p["rule"], 2, False))
    elif change == "expiry":
        asyncio.run(pg_raw.execute("UPDATE fix_proposals SET expires_at = NOW() WHERE id = $1", p["id"]))
    else:
        for enabled in (False, True):
            _ok(env["admin"].put(API + "/control", json={"enabled": enabled}))
    assert not asyncio.run(_claim(job_id))
    assert asyncio.run(db.get_job(job_id))["status"] == "cancelled"
    assert _decide(p, client=env["admin"]).status_code == 409


def _previous_start(host):
    asyncio.run(pg_raw.execute(
        """INSERT INTO fix_proposals (event_id, host_id, rule_id, revision, plan_json, state, started_at, expires_at, ended_at)
           VALUES (-1, $1, 1, 1, '{}', 'unknown', NOW() - INTERVAL '29 minutes', NOW(), NOW())""", host,
    ))


def _closed_window(env, policy="block_outside_window"):
    return asyncio.run(db.create_maintenance_window(
        "Lab window", "2099-01-01 01:00:00", "2099-01-01 02:00:00", group_ids=[env["group"]], policy=policy,
    ))


def test_fix_limit_and_window_leave_pending(env, proposal):
    p = proposal
    window = _closed_window(env)
    assert _ok(p["reviewer"].get(INBOX))[0]["gate"]["block"]
    assert _decide(p).status_code == 409
    asyncio.run(db.delete_maintenance_window(window))
    _previous_start(env["host"])
    assert _decide(p).status_code == 409
    assert _ok(p["reviewer"].get(p["path"]))["state"] == "pending"
    assert not asyncio.run(db.get_all_jobs())


def test_fix_shared_rolling_hour_limit(proposal):
    asyncio.run(pg_raw.execute(
        """INSERT INTO fix_proposals (event_id, host_id, rule_id, revision, plan_json, state, started_at, expires_at, ended_at)
           SELECT -i, -i, 1, 1, '{}', 'unknown', NOW() - INTERVAL '59 minutes', NOW(), NOW()
           FROM generate_series(1,20) AS i"""
    ))
    assert _decide(proposal).status_code == 409
    asyncio.run(pg_raw.execute("UPDATE fix_proposals SET started_at = NOW() - INTERVAL '61 minutes' WHERE event_id = -1"))
    assert _ok(_decide(proposal))["job_id"]


def test_fix_stop_between_driver_commands(proposal, monkeypatch):
    job_id = _ok(_decide(proposal))["job_id"]
    sent = []

    class Connection:
        def send_config_set(self, commands, **kwargs):
            sent.extend(commands)
            asyncio.run(db.set_fix_control(False, "lab-admin", ""))

    async def execute(*args):
        session = _common.DeviceSession(NetflowEnabler(), Connection(), "192.0.2.40", "lab-edge", _common.SessionRecord())
        with pytest.raises(RuntimeError, match="Inspect"):
            await session.configure(["first", "second"])
        assert session.changed and not session.saved
        await db.finish_job(job_id, status="failed")

    monkeypatch.setattr(jobs, "_run_job", execute)
    guard = asyncio.run(_claim(job_id))
    asyncio.run(guard.run())
    assert sent == ["first"]
    assert _ok(proposal["reviewer"].get(proposal["path"]))["state"] == "unknown"


def test_fix_warning_bound_to_verdict(env, proposal):
    p = proposal
    window = _closed_window(env, "warn_outside_window")
    ack = _ok(p["reviewer"].get(INBOX))[0]["gate"]["ack"]
    assert _decide(p).status_code == 409
    assert _ok(_decide(p, warning_ack=ack))["job_id"]
    asyncio.run(db.delete_maintenance_window(window))
    _closed_window(env, "warn_outside_window")
    [job] = asyncio.run(db.get_queued_jobs())
    assert not asyncio.run(_claim(job["id"]))
    assert asyncio.run(db.get_job(job["id"]))["status"] == "cancelled"


def test_fix_ended_before_approval(proposal):
    asyncio.run(db.acknowledge_monitoring_alert(proposal["alert_id"], "operator"))
    assert _decide(proposal).status_code == 409
    assert not asyncio.run(db.get_all_jobs())


def test_fix_capacity_wait_and_interrupted_runner(env, proposal):
    job_id = _ok(_decide(proposal))["job_id"]
    asyncio.run(pg_raw.execute(
        """INSERT INTO fix_proposals (event_id, host_id, rule_id, revision, plan_json, state, started_at, expires_at, heartbeat_at)
           SELECT -i, -i, 1, 1, '{}', 'running', NOW(), NOW(), NOW() FROM generate_series(1,4) AS i"""
    ))
    assert not asyncio.run(_claim(job_id))
    assert asyncio.run(db.get_job(job_id))["status"] == "queued"
    asyncio.run(pg_raw.execute("UPDATE fix_proposals SET state = 'unknown' WHERE event_id = -1"))
    guard = asyncio.run(_claim(job_id))
    assert guard
    asyncio.run(pg_raw.execute(
        "UPDATE fix_proposals SET heartbeat_at = NOW() - INTERVAL '2 minutes' WHERE id = $1", proposal["id"],
    ))
    asyncio.run(db.reconcile_fixes())
    assert not asyncio.run(_claim(job_id))
    assert asyncio.run(db.fix_capacity_full(10))
    assert _decide(proposal, "inspected").status_code == 403
    _ok(_decide(proposal, "inspected", client=env["admin"]))
    assert not asyncio.run(db.fix_capacity_full(10))
    assert not asyncio.run(db.finish_job(job_id, status="success"))
    assert asyncio.run(db.get_job(job_id))["end_reason"] == "interrupted"
    with pytest.raises(RuntimeError):
        asyncio.run(guard.before_write())


def test_fix_owner_cancel_and_replay(env, proposal):
    job_id = _ok(_decide(proposal))["job_id"]
    assert _decide(proposal, "cancel").status_code == 403
    _ok(_decide(proposal, "cancel", client=env["owner"]))
    assert not asyncio.run(_claim(job_id))
    assert asyncio.run(db.get_job(job_id))["status"] == "cancelled"
    assert _decide(proposal).status_code == 409


def test_fix_stop_never_drains_pre_stop_events(env, proposal):
    host = env["host"]
    admin = env["admin"]
    assert proposal["reviewer"].put(API + "/control", json={"enabled": False}).status_code == 403
    asyncio.run(db.create_monitoring_alert(host, None, "threshold", TRAFFIC["metric"], "before", dedup_key="before"))
    _ok(admin.put(API + "/control", json={"enabled": False}))
    asyncio.run(db.create_monitoring_alert(host, None, "threshold", TRAFFIC["metric"], "during", dedup_key="during"))
    _ok(admin.put(API + "/control", json={"enabled": True}))
    assert not asyncio.run(fix_matcher.match_pass())
    assert _decide(proposal).status_code == 409
    assert not _ok(admin.get(INBOX))
    assert not asyncio.run(db.get_all_jobs())


def _enable(env, **changes):
    url = _new(env, **changes)
    assert _ok(_switch(env["owner"], url, 1, True))["enabled"]
    return url


async def _linked_finding(trigger, host, alert, *, before_finish=None):
    book = await db.get_diagnosis_runbook(trigger["runbook_id"])
    run_id = await db.create_diagnosis_run(book, {"id": host}, started_by="", alert_id=alert)
    assert await db.finish_diagnosis_step(run_id, 1, "pass", "busy")
    if before_finish:
        await before_finish(alert)
    assert await db.finish_diagnosis_run(run_id, "finished", "busy", "Device busy")


@pytest.fixture
def recovery(env, export_job, reviewer, monkeypatch, request):
    rule = _enable(env, **export_job, trigger=TRAFFIC, approver_group_ids=[], require_change_window=False)
    metric = TRAFFIC["metric"]
    threshold = asyncio.run(db.create_alert_rule("Lab traffic", metric, value=80, interface_scope="all"))
    reads = {"rate": 95, "index": 7, "polls": [], "threshold": threshold, "reply": (
        "Flow export v9 is enabled for main cache\n  Exporting flows to 192.0.2.1 (2055)\n"
        "  {count} flows exported in {count} udp datagrams"
    )}

    class Session:
        def send_command(self, command, **kwargs):
            if "xe" in reads:
                reads["commands"].append(command)
                return reads["xe"][command].format(count=20 + len(reads["polls"]))
            assert command == "show ip flow export"
            return reads["reply"].format(count=20 + len(reads["polls"]))

    @asynccontextmanager
    async def connect(*args, **kwargs):
        assert kwargs["trusted_keys"] == ["lab-key"]
        yield Session(), []

    async def poll(host):
        reads["polls"].append(host)
        started = datetime.now(UTC).isoformat()
        index = reads["index"]
        name = reads.get("name", PORT_NAME)
        details = reads.get("ports", [{
            "if_index": index, "name": name, "status": reads.get("status", "up"),
            "speed_mbps": 1000, "in_bandwidth_mbps": reads.get("bandwidth", 100),
        }])
        result = monitoring._blank_poll_result(host)
        if "processors" in reads:
            oid = reads.get("cpu_oid", CPU_OID)
            agent = snmp_health_fakes.Agent(
                {f"{oid}.{k}": str(v) for k, v in reads["processors"].items()},
                cut={oid} if reads.get("cut") else set(),
            )
            result = await snmp_health_fakes.poll(monkeypatch, {
                "id": host, "ip_address": "192.0.2.40", "device_type": "cisco_ios",
                monitoring._REMOTE_OID_MAP_KEY: {"cpu_oid": oid},
            }, agent)
        elif "cpu" in reads:
            result.update(cpu_percent=reads["cpu"], cpu_per_cpu={"1": reads["cpu"]}, cpu_complete_oid=CPU_OID)
        poll_id = await db.create_monitoring_poll(host, if_details=json.dumps(details), cpu_percent=result["cpu_percent"])
        result.update(
            poll_started_at=reads.get("started", started), read_at=datetime.now(UTC).isoformat(),
            if_details=details, if_rates={index: {metric: reads["rate"]}},
            traffic_previous={str(index): {"if_name": name, "polled_at": reads.get("baseline", started)}},
            memory_percent=reads.get("memory"),
        )
        if "ports" in reads:
            result["if_down_count"] = sum(i["status"] == "down" for i in details)
            result["if_up_count"] = sum(i["status"] == "up" for i in details)
            result["if_table_incomplete"] = reads.get("incomplete", False)
        if "tunnels" in reads:
            monitoring._apply_cli_readings(result, {"vpn": "\n".join(reads["tunnels"])})
        if "summary" in reads:
            monitoring._apply_cli_readings(result, {
                "route_summary_count": monitoring._parse_route_summary_count(reads["summary"]),
                "routes_full": reads.get("table", ""),
            })
        result["cli_carried"] = reads.get("carried", False)
        if "peer" in reads:
            peer = reads["peer"]
            state, klass, text = {
                "down": (ipsec_health.STATE_DOWN, snmp_health.DOWN, ipsec_health.STATUS_GONE),
                "up": (ipsec_health.STATE_UP, snmp_health.OK, ipsec_health.STATUS_UP),
                "idle": (ipsec_health.STATE_IDLE, snmp_health.OK, ipsec_health.STATUS_IDLE),
            }[reads["tunnel"]]
            item = ipsec_health._item(ipsec_health.peer_index(peer), f"IPsec peer {peer}", "", text, state, klass)
            result[ipsec_health.RESULT_KEY] = {"source": "cisco_ipsec_flow", "items": [item]}
            ipsec_health.apply_to_result(result)
        if reads.get("stale"):
            result["read_at"] = "2020-01-01T00:00:00+00:00"
        await monitoring._evaluate_alerts_for_poll(
            result, poll_id, env["group"], [await db.get_alert_rule(reads["threshold"])],
        )
        return {"hosts_polled": 1, "remote": 0}

    def run(host, status="success", linked=None, *, before_finish=None):
        active = rule
        if "xe" in reads:
            reads["commands"] = []
            active = _enable(
                env, **export_job, device_types=["cisco_xe"], trigger=TRAFFIC,
                approver_group_ids=[], require_change_window=False,
            )
        if linked:
            trigger = _busy_trigger(env["owner"])
            active = _enable(env, **export_job, trigger=trigger, approver_group_ids=[], require_change_window=False)
            reads["rate"] = 10
            if linked == "if_down":
                reads["threshold"] = asyncio.run(db.create_alert_rule("Link down", linked, value=1, interface_scope="all"))
                reads["status"] = "down"
            elif linked == interface_rules.CRITICAL_DOWN_METRIC:
                asyncio.run(db.replace_critical_interfaces(host, [PORT_NAME], created_by="lab-operator"))
                monitoring.clear_critical_interface_cache()
                request.addfinalizer(monitoring.clear_critical_interface_cache)
                reads["status"] = "down"
            elif linked == "vpn_down" and "tunnels" not in reads:
                reads.update(peer="192.0.2.70", tunnel="down")
            elif linked == "cpu" and "processors" not in reads:
                reads["cpu"] = 95
        asyncio.run(poll(host))
        if linked:
            alerts = asyncio.run(db.get_monitoring_alerts(host, acknowledged=False))
            [alert] = [a for a in alerts if a["metric"] == linked]
            asyncio.run(_linked_finding(trigger, host, alert["id"], before_finish=before_finish))
        assert asyncio.run(fix_matcher.match_pass()) == 1
        [p] = _ok(reviewer.get(INBOX))
        p.update(reviewer=reviewer, path=f"{API}/proposals/{p['id']}", rule=active)
        job = _ok(_decide(p))["job_id"]
        assert asyncio.run(_claim(job))
        assert asyncio.run(db.finish_job(
            job, status, hosts_ok=int(status == "success"), hosts_failed=int(status != "success"),
        ))
        # The runner may exit immediately after finish_job commits.
        assert _ok(reviewer.get(p["path"]))["state"] == "verifying"
        reads["polls"].clear()
        return p

    monkeypatch.setattr(monitoring, "poll_host_now", poll)
    monkeypatch.setattr(_common, "connect_device", connect)
    return reads, run


def _check_recovery(p, attempts=3):
    async def competing_servers():
        await pg_raw.execute("UPDATE fix_proposals SET check_due = NOW() WHERE id = $1", p["id"])
        await asyncio.gather(fix_matcher.verification_pass(), fix_matcher.verification_pass())

    for _ in range(attempts):
        asyncio.run(competing_servers())
    return _ok(p["reviewer"].get(p["path"]))


def test_fix_verified_only_after_rule_confirms_recovery(env, recovery):
    reads, run = recovery
    p = run(env["host"])
    reads["rate"] = 10
    baseline = _check_recovery(p, 1)
    assert baseline["state"] == "verifying" and baseline["check_poll_id"]
    result = _check_recovery(p, 1)
    assert result["state"] == "verified" and result["check_attempts"] == 2
    assert result["check_poll_id"] != baseline["check_poll_id"] and reads["polls"] == [env["host"]] * 2
    detail = _ok(env["owner"].get(f"/api/monitoring/alerts/{p['alert_id']}"))
    assert detail["alert"]["resolved_by"] == db.AUTO_RESOLVED
    assert detail["fix_outcome"] == result and "fix_proposal" not in detail
    assert not _ok(env["owner"].get(API + "/notices"))
    # Same row, new occurrence: the old result cannot speak for it.
    reads["rate"] = 95
    asyncio.run(monitoring.poll_host_now(env["host"]))
    assert "fix_outcome" not in _ok(env["owner"].get(f"/api/monitoring/alerts/{p['alert_id']}"))


@pytest.mark.parametrize("case", [
    "missing", "manual", "contradictory", "changed_port", "stale", "unsupported", "wrong_collector", "changed_rule",
    "mixed_caches", "unchanged", "mixed_destinations", "old_interval", "in_flight", "missing_start", "bandwidth",
])
def test_fix_uncertain_evidence_is_not_recovery_or_failure(env, recovery, case, monkeypatch):
    reads, run = recovery
    p = run(env["host"])
    if case == "missing":
        reads["rate"] = None
    elif case == "manual":
        assert asyncio.run(db.resolve_alerts_by_operator([p["alert_id"]], "lab-operator"))
        reads["rate"] = None
    elif case == "old_interval":
        reads.update(rate=10, baseline="2020-01-01T00:00:00+00:00")
    elif case in ("in_flight", "missing_start"):
        reads.update(rate=10, started="2020-01-01T00:00:00+00:00" if case == "in_flight" else None)
    elif case == "contradictory":
        reads.update(rate=10, reply="Flow export is disabled")
    elif case == "changed_port":
        reads["index"] = 8
    elif case == "bandwidth":
        # The same 95 Mbps appears healthy solely because of an override.
        reads.update(bandwidth=1000, rate=9.5)
    elif case == "stale":
        reads["stale"] = True
    elif case == "wrong_collector":
        reads.update(rate=10, reply=reads["reply"].replace("192.0.2.1", "192.0.2.2"))
    elif case == "unchanged":
        reads.update(rate=10, reply=reads["reply"].format(count=24))
    elif case == "mixed_caches":
        other = reads["reply"].replace("main cache", "aggregation cache").replace("192.0.2.1", "192.0.2.2")
        reads.update(rate=10, reply=reads["reply"].format(count=0) + "\n" + other)
    elif case == "mixed_destinations":
        reads.update(rate=10, reply=reads["reply"].replace("(2055)", "(2055)\n  Exporting flows to 192.0.2.2 (2055)"))
    elif case == "changed_rule":
        _ok(_switch(env["owner"], p["rule"], p["revision"], False))
        _ok(_switch(env["owner"], p["rule"], p["revision"] + 1, True))
    else:
        monkeypatch.setattr(ops, "RECOVERY_CHECKS", frozenset())
    result = _check_recovery(p)
    assert result["state"] == "unknown" and not result["rule_disabled"]
    assert reads["polls"] == [env["host"]] * 3
    assert _ok(env["owner"].get(API + "/notices")) == [result]
    assert _ok(env["owner"].get(p["rule"]))["enabled"]


def test_fix_exporter_activity_is_specific_to_the_named_xe_exporter():
    inputs = {"collector_ip": "192.0.2.1", "collector_port": 2055}

    def sample(count, other, previous=None):
        reply = (
            "Flow Exporter PLEXUS-EXPORT:\n  Destination IP address: 192.0.2.1\n"
            f"  Destination Port: 2055\n  Successfully sent: {count} packets\n"
            f"Flow Exporter OTHER:\n  Successfully sent: {other} packets"
        )
        return fix_execution._export_status(reply, inputs, "cisco_xe", previous)

    status, first = sample(15, 0)
    assert status != "exporting"
    assert sample(15, 20, first)[0] != "exporting"
    assert sample(16, 20, first)[0] == "exporting"


@pytest.mark.parametrize("case", ["recovered", "still_down", "other_exporter", "conflicting_destination"])
def test_fix_xe_reads_named_exporter_statistics(env, recovery, case):
    reads, run = recovery
    host = asyncio.run(db.add_host(env["group"], "lab-xe", "192.0.2.55", "cisco_xe", address_confirmed=True))
    config = "show flow exporter PLEXUS-EXPORT"
    stats = "show flow exporter PLEXUS-EXPORT statistics"
    reads["xe"] = {
        config: (
            "Flow Exporter PLEXUS-EXPORT:\n  Transport Configuration:\n"
            "    Destination IP address: 192.0.2.1\n    Destination Port: 2055"
        ),
        stats: (
            "Flow Exporter PLEXUS-EXPORT:\n  Packet send statistics (last cleared 00:01:00 ago):\n"
            "    Successfully sent: {count} (1200 bytes)\nFlow Exporter OTHER:\n  Successfully sent: 400"
        ),
    }
    if case == "other_exporter":
        reads["xe"][stats] = "Flow Exporter OTHER:\n  Successfully sent: {count}"
    elif case == "conflicting_destination":
        reads["xe"][stats] = "Flow Exporter PLEXUS-EXPORT:\n  Destination Port: 9999\n  Successfully sent: {count}"
    p = run(host)
    if case != "still_down":
        reads["rate"] = 10
    result = _check_recovery(p)
    assert result["state"] == {"recovered": "verified", "still_down": "still_failing"}.get(case, "unknown")
    assert reads["commands"] == [config, stats] * (2 if case == "recovered" else 3)


def test_fix_cannot_use_a_different_alerts_clear(env, recovery):
    reads, run = recovery
    asyncio.run(db.update_alert_rule(reads["threshold"], cooldown_minutes=0))
    p = run(env["host"])
    reads["name"] = "GigabitEthernet1/0/8"
    assert _check_recovery(p, 1)["check_poll_id"] is None
    assert asyncio.run(db.get_monitoring_alert(p["alert_id"]))["state"] == "resolved"
    reads["name"] = PORT_NAME
    assert _check_recovery(p, 1)["state"] == "verifying"
    [replacement] = asyncio.run(db.get_monitoring_alerts(env["host"], acknowledged=False))
    assert replacement["id"] != p["alert_id"]
    reads["rate"] = 10
    result = _check_recovery(p, 1)
    assert asyncio.run(db.get_monitoring_alert(replacement["id"]))["state"] == "resolved"
    assert result["state"] == "unknown" and result["check_poll_id"] is None


@pytest.mark.parametrize("recovers", [False, True])
def test_fix_linked_to_interface_status_uses_original_index(env, recovery, recovers):
    reads, run = recovery
    p = run(env["host"], linked="if_down")
    if recovers:
        reads["status"] = "up"
    result = _check_recovery(p)
    assert result["state"] == ("verified" if recovers else "still_failing")
    assert result["check_poll_id"]


@pytest.mark.parametrize("metric", ["if_down", "interface_down"])
def test_fix_generated_port_label_cannot_identify_a_reused_index(env, recovery, monkeypatch, metric):
    reads, run = recovery
    monkeypatch.setitem(monitoring.state.MONITORING_CONFIG, "interface_down_alert_scope", "all")
    reads["name"] = "ifIndex-7"
    if metric == "interface_down":
        reads["ports"] = [{"name": reads["name"], "if_index": 7, "status": "down"}]
    p = run(env["host"], linked=metric)
    reads["ports"] = [{"name": reads["name"], "if_index": 7, "status": "up"}]
    assert _check_recovery(p)["state"] == "unknown"


def test_fix_linked_diagnosis_pins_port_before_repeat(env, recovery):
    reads, run = recovery

    async def replace_port(alert_id):
        raising = await db.get_monitoring_alert(alert_id)
        reads["index"] = 8
        await monitoring.poll_host_now(env["host"])
        repeat = await db.get_monitoring_alert(alert_id)
        assert repeat["state"] == "open" and repeat["poll_id"] != raising["poll_id"]

    p = run(env["host"], linked="if_down", before_finish=replace_port)
    assert asyncio.run(db.fix_context(p["id"]))["evidence"]["condition"]["if_index"] == 7
    reads["status"] = "up"
    result = _check_recovery(p)
    assert asyncio.run(db.get_monitoring_alert(p["alert_id"]))["resolved_by"] == db.AUTO_RESOLVED
    assert result["state"] == "unknown" and result["check_poll_id"] is None


@pytest.mark.parametrize("case", ["up", "down", "admin_down", "removed", "excluded", "replaced"])
def test_fix_linked_critical_port_requires_measured_state(env, recovery, case):
    reads, run = recovery
    p = run(env["host"], linked=interface_rules.CRITICAL_DOWN_METRIC)
    if case == "excluded":
        asyncio.run(db.replace_critical_interfaces(env["host"], [], created_by="lab-operator"))
        monitoring.clear_critical_interface_cache()
    elif case == "removed":
        reads["name"] = "GigabitEthernet1/0/9"
    elif case == "replaced":
        reads.update(index=8, status="up")
    else:
        reads["status"] = case
    result = _check_recovery(p)
    assert result["state"] == {"up": "verified", "down": "still_failing"}.get(case, "unknown")
    assert bool(result["check_poll_id"]) == (case in ("up", "down"))
    alert = asyncio.run(db.get_monitoring_alert(p["alert_id"]))
    assert alert["state"] == ("open" if case in ("down", "removed") else "resolved")


def test_fix_flapping_retires_muted_critical_alert_without_recovery(env, recovery, monkeypatch):
    reads, run = recovery
    host = env["host"]
    config = monitoring.state.MONITORING_CONFIG
    monkeypatch.setitem(config, "interface_down_alert_scope", "all")
    monkeypatch.setitem(config, "flap_change_count", 4)
    asyncio.run(db.record_availability_transitions_batch([
        (host, "interface", str(reads["index"]), old, new, None)
        for old, new in [("up", "down"), ("down", "up"), ("up", "down")]
    ]))
    p = run(host, linked=interface_rules.CRITICAL_DOWN_METRIC)
    asyncio.run(db.create_alert_suppression(
        "Mute critical ports", "2099-01-01 00:00:00", host_id=host, metric=interface_rules.CRITICAL_DOWN_METRIC,
    ))
    monkeypatch.setitem(config, "flap_change_count", 3)

    result = _check_recovery(p)
    alerts = asyncio.run(db.get_monitoring_alerts(host, acknowledged=False))
    assert any(a["dedup_key"] == interface_rules.flapping_key(host, PORT_NAME) for a in alerts)
    assert asyncio.run(db.get_monitoring_alert(p["alert_id"]))["resolved_by"] == db.AUTO_RESOLVED
    # The exporter counters rose on successive reads, but the port never came up.
    assert reads["status"] == "down" and asyncio.run(db.fix_context(p["id"]))["check_result"] == "exporting"
    assert result["state"] == "unknown" and result["check_poll_id"] is None


@pytest.mark.parametrize("case", [
    "up", "down", "admin_down", "missing", "replaced", "duplicate", "flapping", "scope", "repeat", "incomplete",
])
def test_fix_interface_count_needs_every_counted_port(env, recovery, monkeypatch, case):
    reads, run = recovery
    host = env["host"]
    config = monitoring.state.MONITORING_CONFIG
    monkeypatch.setitem(config, "interface_down_alert_scope", "all")
    monkeypatch.setitem(config, "flap_change_count", 4)
    # More than the five names shown in the alert message.
    ports = [{"name": f"GigabitEthernet1/0/{n}", "if_index": n, "status": "down"} for n in range(2, 8)]
    reads["ports"] = ports

    async def repeat(_alert_id):
        if case == "repeat":
            reads["ports"] = [{"name": "GigabitEthernet1/0/8", "if_index": 8, "status": "down"}]
            await monitoring.poll_host_now(host)

    p = run(host, linked="interface_down", before_finish=repeat)
    assert asyncio.run(db.bulk_acknowledge_alerts([p["alert_id"]], "lab-operator")) == 1
    reads["ports"] = [{**i, "status": "up"} for i in ports]
    last = reads["ports"][-1]
    if case == "missing":
        reads["ports"].pop()
    elif case == "incomplete":
        reads["incomplete"] = True
    elif case == "duplicate":
        reads["ports"].append(dict(last))
    elif case == "replaced":
        last["if_index"] = 88
    elif case == "scope":
        monkeypatch.setitem(config, "interface_down_alert_scope", "critical")
        last["status"] = "down"
    elif case == "flapping":
        last["status"] = "down"
        asyncio.run(db.record_availability_transitions_batch([
            (host, "interface", "7", old, new, None)
            for old, new in [("up", "down"), ("down", "up"), ("up", "down")]
        ]))
        monkeypatch.setitem(config, "flap_change_count", 3)
    elif case != "repeat":
        last["status"] = case
    result = _check_recovery(p)
    assert result["state"] == {"up": "verified", "down": "still_failing"}.get(case, "unknown")
    alert = asyncio.run(db.get_monitoring_alert(p["alert_id"]))
    assert alert["state"] == ("acknowledged" if case == "down" else "resolved")


@pytest.mark.parametrize("case", [
    "up", "down", "missing", "carried", "duplicate", "different_source", "ambiguous", "inactive",
])
def test_fix_cli_count_needs_fresh_peer_readings(env, recovery, case):
    reads, run = recovery
    reads["tunnels"] = [f"192.0.2.{n} 198.51.100.4 MM_NO_STATE 101 ACTIVE" for n in range(10, 12)]
    p = run(env["host"], linked="vpn_down")
    reads["tunnels"] = [row.replace("MM_NO_STATE", "QM_IDLE") for row in reads["tunnels"]]
    if case == "missing":
        reads["tunnels"].pop()
    elif case == "carried":
        reads["carried"] = True
    elif case == "duplicate":
        reads["tunnels"].append(reads["tunnels"][0])
    elif case == "down":
        reads["tunnels"][0] = "192.0.2.10 198.51.100.4 MM_NO_STATE 101 ACTIVE"
    elif case == "different_source":
        reads["tunnels"][0] = "192.0.2.10 198.51.100.5 QM_IDLE 102 ACTIVE"
    elif case == "ambiguous":
        reads["tunnels"][0] = "192.0.2.10 unknown QM_IDLE 102 ACTIVE"
    elif case == "inactive":
        reads["tunnels"][0] = "192.0.2.10 198.51.100.4 QM_IDLE 102 INACTIVE"
    result = _check_recovery(p)
    assert result["state"] == {"up": "verified", "down": "still_failing"}.get(case, "unknown")
    assert bool(result["check_poll_id"]) == (case in ("up", "down"))


@pytest.mark.parametrize("metric,case", [
    ("cpu", "returned"), ("cpu", "partial"), ("cpu", "missing"),
    ("route_count", "returned"), ("route_count", "unreadable"), ("route_count", "carried"), ("route_count", "missing"),
])
def test_fix_linked_no_data_needs_a_complete_new_reading(env, recovery, metric, case):
    reads, run = recovery
    reads["threshold"] = asyncio.run(db.create_alert_rule("Missing reading", metric, rule_type="no_data"))
    if metric == "cpu":
        reads["processors"] = {}
    p = run(env["host"], linked=metric)
    assert asyncio.run(db.get_monitoring_alert(p["alert_id"]))["alert_type"] == "no_data"

    if metric == "cpu" and case != "missing":
        reads.update(processors={1: 20, 2: 40}, cut=case == "partial")
    elif metric == "route_count" and case != "missing":
        reads.update(
            summary="unreadable" if case == "unreadable" else "Total number of routes: 0",
            carried=case == "carried",
        )
    result = _check_recovery(p)
    assert result["check_result"] == "exporting"
    assert result["state"] == ("verified" if case == "returned" else "unknown")
    assert bool(result["check_poll_id"]) == (case == "returned")


@pytest.mark.parametrize("summary,table,expected", [
    ("Total number of routes: 0", "", "verified"),
    ("Total number of routes: 110", "", "still_failing"),
    ("unreadable", "", "unknown"),
    ("unreadable", "% Invalid input detected", "unknown"),
])
def test_fix_routes_need_a_measured_total(env, recovery, summary, table, expected):
    reads, run = recovery
    reads["threshold"] = asyncio.run(db.create_alert_rule("Routes", "route_count", value=100))
    reads["summary"] = "Total number of routes: 120"
    p = run(env["host"], linked="route_count")
    reads.update(summary=summary, table=table)
    assert _check_recovery(p)["state"] == expected


@pytest.mark.parametrize("bad_baseline", [False, True])
def test_fix_route_rate_needs_two_measured_totals(env, recovery, bad_baseline):
    reads, run = recovery
    reads["threshold"] = asyncio.run(db.create_alert_rule(
        "Rising routes", "route_count", rule_type="rate_of_change", value=1,
    ))
    reads["summary"] = "Total number of routes: 90"
    asyncio.run(monitoring.poll_host_now(env["host"]))
    reads["summary"] = "Total number of routes: 120"
    p = run(env["host"], linked="route_count")
    reads["summary"] = "unreadable" if bad_baseline else "Total number of routes: 100"
    reads["table"] = "% Invalid input detected"
    assert _check_recovery(p, 1)["state"] == "verifying"
    reads["summary"] = "Total number of routes: 0"
    result = _check_recovery(p, 1)
    assert result["state"] == ("verifying" if bad_baseline else "verified")
    assert bool(result["check_poll_id"]) != bad_baseline


@pytest.mark.parametrize("compound", [False, True])
@pytest.mark.parametrize("case", ["healthy", "missing", "substitute", "cut", "different_oid"])
def test_fix_cpu_needs_the_same_complete_walk(env, recovery, monkeypatch, compound, case):
    reads, run = recovery
    monkeypatch.setitem(monitoring.state.MONITORING_CONFIG, "cpu_threshold", 100 if compound else 90)
    monkeypatch.setitem(monitoring.state.MONITORING_CONFIG, "memory_threshold", 100)
    reads["processors"] = {1: 85, 2: 99}
    if compound:
        conditions = {"match": "all", "groups": [{"match": "all", "conditions": [
            {"metric": "cpu", "operator": ">=", "value": 90},
        ]}]}
        reads["threshold"] = asyncio.run(db.create_alert_rule("Load", "memory", value=80, conditions=json.dumps(conditions)))
        reads["memory"] = 85
    p = run(env["host"], linked="memory" if compound else "cpu")
    reads.update(processors={1: 85, 2: 40}, memory=40)
    if case == "missing":
        reads["processors"].pop(2)
    elif case == "substitute":
        reads["processors"] = {1: 85, 3: 40}
    elif case == "cut":
        reads["cut"] = True
    elif case == "different_oid":
        reads["cpu_oid"] = "1.3.6.1.2.1.25.3.3.1.2"
    assert _check_recovery(p)["state"] == ("verified" if case == "healthy" else "unknown")


@pytest.mark.parametrize("memory", [None, 85, 40])
def test_fix_compound_clear_requires_all_readings_healthy(env, recovery, monkeypatch, memory):
    reads, run = recovery
    monkeypatch.setitem(monitoring.state.MONITORING_CONFIG, "cpu_threshold", 100)
    compound = {"match": "all", "groups": [{"match": "all", "conditions": [
        {"metric": "memory", "operator": ">=", "value": 80},
    ]}]}
    reads["threshold"] = asyncio.run(db.create_alert_rule("Load", "cpu", value=90, conditions=json.dumps(compound)))
    reads["memory"] = 85
    p = run(env["host"], linked="cpu")
    reads.update(cpu=50, memory=memory)
    result = _check_recovery(p)
    assert asyncio.run(db.get_monitoring_alert(p["alert_id"]))["state"] == "resolved"
    assert result["state"] == ("verified" if memory == 40 else "unknown")


@pytest.mark.parametrize("action", ["acknowledge", "resolve", "undo", "suppress", "incomplete"])
def test_fix_latest_read_overrides_earlier_healthy_clear(env, recovery, action):
    reads, run = recovery
    p = run(env["host"])
    host = env["host"]
    if action == "acknowledge":
        assert asyncio.run(db.acknowledge_matching_alerts("lab-operator", host_id=host))[0] == 1
    elif action in ("resolve", "undo"):
        count, change = asyncio.run(db.resolve_matching_alerts("lab-operator", host_id=host))
        assert count == 1
        if action == "undo":
            assert asyncio.run(db.undo_alert_bulk_change(change))["restored"] == 1
    reads["rate"] = 10
    first = _check_recovery(p, 1)
    assert first["check_poll_id"] and first["state"] == "verifying"
    asyncio.run(db.create_alert_suppression(
        "Mute traffic", "2099-01-01 00:00:00", host_id=host, metric=TRAFFIC["metric"],
    ))
    reads["rate"] = None if action == "incomplete" else 95
    result = _check_recovery(p, 2)
    assert result["state"] == ("unknown" if action == "incomplete" else "still_failing")
    assert result["check_poll_id"] != first["check_poll_id"]
    # Neither the old clear nor a muted recurrence can stand in for a
    # current reading. Verification itself never changes the alert.
    assert asyncio.run(db.get_monitoring_alert(p["alert_id"]))["state"] == "resolved"


@pytest.mark.parametrize("case", ["up", "down", "idle", "removed"])
def test_fix_linked_vpn_requires_same_peer_state(env, recovery, case):
    reads, run = recovery
    p = run(env["host"], linked="vpn_down")
    if case == "removed":
        reads.update(peer="192.0.2.71", tunnel="up")
    else:
        reads["tunnel"] = case
    result = _check_recovery(p)
    assert result["state"] == {"up": "verified", "down": "still_failing"}.get(case, "unknown")
    assert bool(result["check_poll_id"]) == (case in ("up", "down"))
    alert = asyncio.run(db.get_monitoring_alert(p["alert_id"]))
    assert alert["state"] == ("open" if case == "down" else "resolved")


@pytest.mark.parametrize("changed", [False, True])
def test_fix_builtin_recovery_requires_original_threshold(env, recovery, monkeypatch, changed):
    reads, run = recovery
    monkeypatch.setitem(monitoring.state.MONITORING_CONFIG, "cpu_threshold", 90)
    p = run(env["host"], linked="cpu")
    if changed:
        monkeypatch.setitem(monitoring.state.MONITORING_CONFIG, "cpu_threshold", 99)
    else:
        reads["cpu"] = 80
    result = _check_recovery(p)
    assert asyncio.run(db.get_monitoring_alert(p["alert_id"]))["state"] == "resolved"
    assert result["state"] == ("unknown" if changed else "verified")


@pytest.mark.parametrize("case", ["edited", "recovered", "legacy"])
def test_fix_linked_diagnosis_uses_raising_rule_condition(env, recovery, monkeypatch, case):
    reads, run = recovery
    monkeypatch.setitem(monitoring.state.MONITORING_CONFIG, "cpu_threshold", 100)
    rule = reads["threshold"] = asyncio.run(db.create_alert_rule("Lab CPU", "cpu", value=90))

    async def during_diagnosis(alert):
        if case == "edited":
            await db.update_alert_rule(rule, value=99)
        elif case == "legacy":
            await pg_raw.execute("UPDATE monitoring_alerts SET fix_condition_json = NULL WHERE id = $1", alert)

    p = run(env["host"], linked="cpu", before_finish=during_diagnosis)
    if case != "edited":
        reads["cpu"] = 80
    # The exporter counters advance in every case. Raising the threshold
    # clears the very same alert at 95%, without the device recovering.
    result = _check_recovery(p)
    alert = asyncio.run(db.get_monitoring_alert(p["alert_id"]))
    assert alert["rule_id"] == rule and alert["resolved_by"] == db.AUTO_RESOLVED
    assert result["state"] == ("verified" if case == "recovered" else "unknown")


def test_fix_rule_condition_changes_only_on_genuine_reopen(env, recovery, monkeypatch):
    reads, run = recovery
    monkeypatch.setitem(monitoring.state.MONITORING_CONFIG, "cpu_threshold", 100)
    host = env["host"]
    rule = asyncio.run(db.create_alert_rule("Lab CPU", "cpu", value=80))
    reads.update(threshold=rule, cpu=95)
    asyncio.run(monitoring.poll_host_now(host))
    [alert] = asyncio.run(db.get_monitoring_alerts(host, acknowledged=False))
    asyncio.run(db.update_alert_rule(rule, value=90))
    asyncio.run(monitoring.poll_host_now(host))
    snapshot = asyncio.run(pg_raw.fetchval(
        "SELECT fix_condition_json FROM monitoring_alerts WHERE id = $1", alert["id"],
    ))
    assert json.loads(snapshot)["value"] == 80

    reads["cpu"] = 70
    asyncio.run(monitoring.poll_host_now(host))
    p = run(host, linked="cpu")
    assert p["alert_id"] == alert["id"]
    reads["cpu"] = 85
    assert _check_recovery(p)["state"] == "verified"


@pytest.mark.parametrize("started", [False, True])
def test_fix_recovery_skips_unstarted_or_interrupted_jobs(proposal, started):
    job = _ok(_decide(proposal))["job_id"]
    if started:
        assert asyncio.run(_claim(job))
    assert asyncio.run(db.finish_job(job, "failed", before_its_run=True))
    asyncio.run(db.reconcile_fixes())
    assert not asyncio.run(db.claim_fix_checks())
    result = _ok(proposal["reviewer"].get(proposal["path"]))
    assert result["state"] == ("unknown" if started else "stale")


async def _acknowledge(alert_id):
    assert await db.acknowledge_monitoring_alert(alert_id, "lab-operator", expires_minutes=5)


async def _expire_ack(alert_id):
    await pg_raw.execute(
        "UPDATE monitoring_alerts SET ack_expires_at = '2020-01-01 00:00:00' WHERE id = $1", alert_id,
    )
    assert await db.expire_alert_acknowledgements() == 1


@pytest.mark.parametrize("action", ["acknowledge", "clear"])
def test_fix_completion_precedes_reconciliation(env, recovery, action):
    reads, run = recovery
    p = run(env["host"], status="partial")
    reads["rate"] = 10
    if action == "acknowledge":
        asyncio.run(_acknowledge(p["alert_id"]))
    else:
        asyncio.run(monitoring.poll_host_now(env["host"]))
    asyncio.run(db.reconcile_fixes())
    pending = _ok(p["reviewer"].get(p["path"]))
    assert pending["state"] == "verifying" and not pending["stop_requested"]
    assert bool(pending["check_poll_id"]) == (action == "clear")
    result = _check_recovery(p, 2)
    assert result["state"] == "verified" and result["check_poll_id"]
    assert asyncio.run(db.get_monitoring_alert(p["alert_id"]))["resolved_by"] == db.AUTO_RESOLVED


@pytest.mark.parametrize("expires", [False, True], ids=["acknowledged", "expired"])
def test_fix_recovery_survives_acknowledgement(env, recovery, expires):
    reads, run = recovery
    p = run(env["host"])
    first = _check_recovery(p, 1)
    assert first["state"] == "verifying" and first["check_poll_id"]
    asyncio.run(_acknowledge(p["alert_id"]))
    if expires:
        asyncio.run(_expire_ack(p["alert_id"]))
    path = f"/api/monitoring/alerts/{p['alert_id']}"
    assert _ok(env["owner"].get(path))["fix_outcome"] == first

    reads["rate"] = 10
    result = _check_recovery(p, 1)
    assert result["state"] == "verified" and result["check_poll_id"] != first["check_poll_id"]
    detail = _ok(env["owner"].get(path))
    assert detail["alert"]["state"] == "resolved" and detail["alert"]["resolved_by"] == db.AUTO_RESOLVED
    assert detail["fix_outcome"] == result
    for client in (env["owner"], p["reviewer"]):
        assert not _ok(client.get(API + "/notices"))


@pytest.mark.parametrize("manual", [False, True], ids=["later-occurrence", "manual-close"])
def test_fix_measures_after_manual_close_but_not_a_new_occurrence(env, recovery, manual):
    reads, run = recovery
    p = run(env["host"])
    first = _check_recovery(p, 1)
    asyncio.run(_acknowledge(p["alert_id"]))
    if manual:
        assert asyncio.run(db.resolve_alerts_by_operator([p["alert_id"]], "lab-operator"))
    else:
        # The original fault clears, then returns on the same row before
        # the second exporter sample. Neither clear can verify this fix.
        asyncio.run(_expire_ack(p["alert_id"]))
        reads["rate"] = 10
        asyncio.run(monitoring.poll_host_now(env["host"]))
        reads["rate"] = 95
        asyncio.run(monitoring.poll_host_now(env["host"]))
        assert asyncio.run(db.get_monitoring_alert(p["alert_id"]))["state"] == "open"
    reads["rate"] = 10
    result = _check_recovery(p, 2)
    assert result["state"] == ("verified" if manual else "unknown")
    detail = _ok(env["owner"].get(f"/api/monitoring/alerts/{p['alert_id']}"))
    if manual:
        assert detail["alert"]["resolved_by"] == "lab-operator"
        assert result["check_poll_id"] != first["check_poll_id"]
    else:
        assert detail["alert"]["resolved_by"] == db.AUTO_RESOLVED and "fix_outcome" not in detail


def test_fix_failure_ends_only_on_actual_clear(env, recovery, reviewer):
    reads, run = recovery
    p = run(env["host"], status="failed")
    reads["reply"] = reads["reply"].format(count=20)
    assert _check_recovery(p)["state"] == "still_failing"
    reads["rate"] = 10
    asyncio.run(monitoring.poll_host_now(env["host"]))
    reads["rate"] = 95
    asyncio.run(monitoring.poll_host_now(env["host"]))
    assert asyncio.run(fix_matcher.match_pass()) == 1
    [new] = _ok(reviewer.get(INBOX))
    assert new["alert_id"] == p["alert_id"] and new["id"] != p["id"]
    asyncio.run(_acknowledge(new["alert_id"]))
    asyncio.run(_expire_ack(new["alert_id"]))
    assert _decide({**new, "reviewer": reviewer, "path": f"{API}/proposals/{new['id']}"}).status_code == 409
    assert "fix_outcome" not in _ok(reviewer.get(f"/api/monitoring/alerts/{p['alert_id']}"))


def test_fix_failed_alert_not_reproposed_and_repeat_disables_rule(env, recovery, reviewer, export_job):
    reads, run = recovery
    other = user_client(env["admin"], "lab-uninvolved", features=REVIEW)
    for i in range(3):
        host = env["host"] if not i else asyncio.run(
            db.add_host(env["group"], f"lab-more-{i}", f"192.0.2.{50 + i}", address_confirmed=True)
        )
        p = run(host, status=("success", "failed", "partial")[i])
        first = _check_recovery(p, 1)
        assert first["state"] == "verifying" and first["check_poll_id"]
        if i < 2:
            asyncio.run(_acknowledge(p["alert_id"]))
            if i == 1:
                asyncio.run(_expire_ack(p["alert_id"]))
        result = _check_recovery(p, 2)
        assert result["state"] == "still_failing" and reads["polls"] == [host] * 3
        assert bool(result["rule_disabled"]) == (i == 2)
        assert bool(_ok(env["owner"].get(p["rule"]))["enabled"]) == (i < 2)
        path = f"/api/monitoring/alerts/{p['alert_id']}"
        detail = _ok(reviewer.get(path))
        assert detail["alert"]["state"] == ("acknowledged" if i == 0 else "open")
        assert result["check_poll_id"] == detail["alert"]["poll_id"] != first["check_poll_id"]
        assert detail["fix_outcome"] == result
        if i == 0:
            asyncio.run(_expire_ack(p["alert_id"]))
            reopened = _ok(reviewer.get(path))
            assert reopened["alert"]["state"] == "open" and reopened["fix_outcome"] == result
            # A new linked diagnosis is a different event for the same
            # occurrence. It cannot offer another write after the failure.
            trigger = _busy_trigger(env["owner"])
            _enable(env, **export_job, trigger=trigger, approver_group_ids=[], require_change_window=False)
            asyncio.run(_linked_finding(trigger, host, p["alert_id"]))
        assert not asyncio.run(fix_matcher.match_pass()) and not _ok(reviewer.get(INBOX))
        if i == 0:
            assert asyncio.run(pg_raw.fetchval(
                "SELECT outcome FROM fix_events WHERE alert_id = $1 AND run_id IS NOT NULL", p["alert_id"],
            )) == "competing"
        assert len(asyncio.run(db.get_all_jobs())) == i + 1
        assert _ok(reviewer.get(API + "/notices"))[0] == _ok(env["owner"].get(API + "/notices"))[0] == result
        assert not _ok(other.get(API + "/notices"))
    assert result["reason"] == "repeated_failure"


@pytest.mark.parametrize("interruption", ["verified", "unknown", "new_revision", "cleared_failures"])
def test_fix_failure_streak_survives_selective_cleanup(env, recovery, interruption):
    reads, run = recovery

    def attempt(n, outcome):
        host = asyncio.run(db.add_host(env["group"], f"lab-streak-{n}", f"192.0.2.{80 + n}", address_confirmed=True))
        reads["rate"] = 95
        p = run(host)
        reads["rate"] = {"still_failing": 95, "verified": 10, "unknown": None}[outcome]
        result = _check_recovery(p)
        assert result["state"] == outcome
        return p, result

    first, _ = attempt(1, "still_failing")
    if interruption == "new_revision":
        _ok(_switch(env["owner"], first["rule"], first["revision"], False))
        _ok(_switch(env["owner"], first["rule"], first["revision"] + 1, True))
    elif interruption != "cleared_failures":
        between, _ = attempt(2, interruption)
        if interruption == "unknown":
            assert asyncio.run(db.resolve_alerts_by_operator([between["alert_id"]], "lab-operator"))
    second, _ = attempt(3, "still_failing")
    if interruption == "cleared_failures":
        for p in (first, second):
            reads["rate"] = 10
            asyncio.run(monitoring.poll_host_now(p["host_id"]))
    asyncio.run(pg_raw.execute("UPDATE fix_proposals SET ended_at = NOW() - INTERVAL '2 days'"))
    asyncio.run(db.delete_expired_fixes(1))
    assert asyncio.run(pg_raw.fetchval("SELECT COUNT(*) FROM fix_proposals")) == (
        0 if interruption == "cleared_failures" else 2
    )
    _, result = attempt(4, "still_failing")
    assert bool(result["rule_disabled"]) == (interruption == "cleared_failures")


def test_fix_notice_and_result_require_current_access(env, recovery, reviewer):
    _, run = recovery
    p = run(env["host"])
    result = _check_recovery(p)
    assert _ok(reviewer.get(API + "/notices")) == [result]
    reader = user_client(env["admin"], "lab-monitor-only", features=["monitoring"])
    path = f"/api/monitoring/alerts/{p['alert_id']}"
    detail = _ok(reader.get(path))
    assert "fix_outcome" not in detail and "fix_condition_json" not in detail["alert"]
    assert reader.get(API + "/notices").status_code == 403
    user = asyncio.run(db.get_user_by_username("lab-reviewer"))
    group = asyncio.run(db.create_access_group("lab-no-monitoring", "", ["jobs", "jobs.approve"]))
    asyncio.run(db.set_user_groups(user["id"], [group]))
    assert not _ok(reviewer.get(API + "/notices"))
    assert reviewer.get(p["path"]).status_code == 404


def test_fix_recovery_restart_fences_late_reply_and_times_out(env, recovery):
    reads, run = recovery
    p = run(env["host"])
    [claim] = asyncio.run(db.claim_fix_checks())
    assert not asyncio.run(db.claim_fix_checks())
    assert _check_recovery(p, 1)["check_attempts"] == 2
    asyncio.run(fix_execution.verify_fix(claim))
    assert reads["polls"] == [env["host"]]
    asyncio.run(pg_raw.execute(
        "UPDATE jobs SET finished_at = (NOW() - INTERVAL '6 minutes')::text WHERE fix_proposal_id = $1", p["id"],
    ))
    asyncio.run(db.reconcile_fixes())
    assert _ok(env["owner"].get(p["path"]))["state"] == "unknown"
    assert len(asyncio.run(db.get_all_jobs())) == 1


async def _raise_port(host, *, port=PORT_NAME, index=7, key=None):
    poll_id = await db.create_monitoring_poll(host)
    await db.upsert_interface_stats_batch([(host, index, port, 1000, 0, 0)])
    return await db.create_monitoring_alert(
        host, poll_id, "status", "interface_critical_down", "Untrusted text: interface_index=99",
        severity="critical", dedup_key=key or interface_rules.critical_down_key(host, port),
        cooldown_minutes=10, hold_acknowledged=True,
    )


async def _two_servers():
    return sum(await asyncio.gather(fix_matcher.match_pass(), fix_matcher.match_pass()))


def test_alert_plan_repeat_restart_and_reviewers(env):
    admin, host = env["admin"], env["host"]
    reviewer = user_client(admin, "fix-reviewer", features=REVIEW)
    other = user_client(admin, "fix-not-designated", features=REVIEW)
    limited = user_client(admin, "fix-hidden-host", features=REVIEW, write_groups=[env["other"]])
    user = asyncio.run(db.get_user_by_username("fix-reviewer"))
    asyncio.run(db.set_user_groups(user["id"], [env["reviewers"]]))
    _enable(env)
    before = asyncio.run(db.get_all_jobs())
    alert = asyncio.run(_raise_port(host))
    # No live hook or event loop survives. Both passes see durable data.
    assert asyncio.run(_two_servers()) == 1
    path = f"/api/monitoring/alerts/{alert}"
    proposal = _ok(reviewer.get(path))["fix_proposal"]
    assert proposal["inputs"] == {"device_id": host, "interface_index": 7, "profile": "lab"}
    assert proposal["job_name"] == "Lab port" and proposal["hostname"] == "lab-edge"
    assert proposal["if_name"] == PORT_NAME and "credential" not in str(proposal)
    assert _ok(reviewer.get(INBOX)) == [proposal]
    assert _ok(other.get(INBOX)) == [] and _ok(admin.get(INBOX)) == []
    assert limited.get(path).status_code == 404 and _ok(limited.get(INBOX)) == []
    assert env["owner"].get(INBOX).status_code == 403
    assert asyncio.run(_raise_port(host)) == alert
    assert asyncio.run(fix_matcher.match_pass()) == 0
    assert _ok(reviewer.get(INBOX)) == [proposal]
    assert asyncio.run(db.get_all_jobs()) == before
    assert asyncio.run(db.acknowledge_monitoring_alert(alert, "lab-operator"))
    assert _ok(reviewer.get(INBOX)) == [] and "fix_proposal" not in _ok(reviewer.get(path))


def test_reopen_matches_incoming_severity_not_previous_escalation(env, export_job):
    trigger = {**TRAFFIC, "minimum_severity": "critical"}
    _enable(env, **export_job, trigger=trigger, approver_group_ids=[])

    async def reopen(key, severity, *, escalate):
        async def fire(level):
            return await db.create_monitoring_alert(
                env["host"], None, "threshold", TRAFFIC["metric"], "High traffic",
                severity=level, dedup_key=key, cooldown_minutes=10, hold_acknowledged=True,
            )

        alert = await fire("warning")
        assert await fix_matcher.match_pass() == 0
        if escalate:
            assert await db.escalate_alert(alert, "critical", notify=False)
        assert await db.resolve_monitoring_alerts(key) == 1
        assert await fire(severity) == alert
        return alert

    asyncio.run(reopen("escalated", "warning", escalate=True))
    assert asyncio.run(fix_matcher.match_pass()) == 0
    assert not _ok(env["admin"].get(INBOX))
    critical = asyncio.run(reopen("was-warning", "critical", escalate=False))
    assert asyncio.run(fix_matcher.match_pass()) == 1
    assert [p["alert_id"] for p in _ok(env["admin"].get(INBOX))] == [critical]


def test_queued_diagnosis_cannot_follow_a_reopened_alert(env, export_job, monkeypatch):
    import netcontrol.routes.diagnosis as diagnosis
    import routes.db.monitoring as db_monitoring

    trigger = _busy_trigger(env["owner"], on_alerts=["lab-load"])
    _enable(env, **export_job, trigger=trigger, approver_group_ids=[])
    monkeypatch.setitem(diagnosis.state.MONITORING_CONFIG, "diagnosis_on_alert_raise", True)
    monkeypatch.setattr(db_monitoring, "_alert_raised_hook", diagnosis.on_alert_raised)
    monkeypatch.setattr(diagnosis, "_raised_starts", {})
    monkeypatch.setattr(diagnosis, "_raised_tasks", set())
    launched = []

    async def finish(run):
        launched.append(run.alert_id)
        assert await db.finish_diagnosis_step(run.id, 1, "pass", "busy")
        assert await db.finish_diagnosis_run(run.id, "finished", "busy", "Device busy")

    monkeypatch.setattr(diagnosis.diagnosis_runner, "launch", finish)

    async def queued():
        gate = asyncio.Semaphore(0)
        monkeypatch.setattr(diagnosis, "_raised_gate", gate)

        async def fire(key):
            return await db.create_monitoring_alert(
                env["host"], None, "threshold", "lab-load", "Load high",
                dedup_key=key, cooldown_minutes=10, hold_acknowledged=True,
            )

        alert = await fire("old")
        (waiting,) = diagnosis._raised_tasks
        assert not await db.list_diagnosis_runs(alert_id=alert)
        assert await db.resolve_monitoring_alerts("old") == 1
        assert await fire("old") == alert
        gate.release()
        await waiting
        assert not launched and not await db.list_diagnosis_runs(alert_id=alert)
        assert await fix_matcher.match_pass() == 0
        # The same hook can still propose from a request whose occurrence survived.
        current = await fire("current")
        await asyncio.gather(*diagnosis._raised_tasks)
        assert launched == [current]
        assert await fix_matcher.match_pass() == 1
        return current

    current = asyncio.run(queued())
    assert [p["alert_id"] for p in _ok(env["admin"].get(INBOX))] == [current]


def test_clear_reopen_same_alert_and_delayed_finding(env, export_job):
    admin, host = env["admin"], env["host"]
    trigger = _busy_trigger(env["owner"])
    _enable(env, approver_group_ids=[])
    _enable(env, **export_job, trigger=trigger, approver_group_ids=[])
    alert = asyncio.run(_raise_port(host))
    assert asyncio.run(fix_matcher.match_pass()) == 1
    old = _ok(admin.get(INBOX))[0]
    book = asyncio.run(db.get_diagnosis_runbook(trigger["runbook_id"]))
    run = asyncio.run(db.create_diagnosis_run(book, {"id": host}, started_by="", alert_id=alert))
    assert asyncio.run(db.resolve_monitoring_alerts(interface_rules.critical_down_key(host, PORT_NAME))) == 1
    assert not _ok(admin.get(INBOX))
    assert asyncio.run(_raise_port(host)) == alert
    assert asyncio.run(db.finish_diagnosis_step(run, 1, "pass", "busy"))
    assert asyncio.run(db.finish_diagnosis_run(run, "finished", "busy", "Late result"))
    assert [e["run_id"] for e in asyncio.run(db.fix_event_batch())] == [None]
    assert asyncio.run(fix_matcher.match_pass()) == 1
    assert _ok(admin.get(INBOX))[0]["id"] != old["id"]
    assert "fix_proposal" not in _ok(admin.get(f"/api/diagnosis/runs/{run}"))


def test_finished_finding_is_read_only_and_excludes_starter(env, export_job):
    admin, host = env["admin"], env["host"]
    trigger = _busy_trigger(env["owner"])
    _enable(env, **export_job, trigger=trigger, approver_group_ids=[])
    book = asyncio.run(db.get_diagnosis_runbook(trigger["runbook_id"]))
    reviewer = user_client(admin, "fix-finding-reviewer", features=REVIEW)
    hidden = user_client(admin, "fix-other-lab", features=REVIEW, write_groups=[env["other"]])
    before = asyncio.run(db.get_all_jobs())
    for result in ("not_read", "pass"):
        run = asyncio.run(db.create_diagnosis_run(book, {"id": host}, started_by="admin"))
        assert asyncio.run(db.finish_diagnosis_step(run, 1, result, "sample"))
        assert asyncio.run(db.finish_diagnosis_run(run, "finished", "busy", "Ignore this text"))
        assert asyncio.run(fix_matcher.match_pass()) == int(result == "pass")
    path = f"/api/diagnosis/runs/{run}"
    proposal = _ok(reviewer.get(path))["fix_proposal"]
    assert proposal["finding_code"] == "busy" and proposal["alert_id"] is None
    assert proposal["inputs"]["device_id"] == host and proposal["inputs"]["collector_ip"] == "192.0.2.1"
    assert _ok(reviewer.get(INBOX)) == [proposal] and not _ok(admin.get(INBOX))
    assert hidden.get(path).status_code == 404 and not _ok(hidden.get(INBOX))
    assert asyncio.run(db.get_all_jobs()) == before


def test_linked_finding_shares_plan_and_needs_alert_access(env, export_job):
    host, admin = env["host"], env["admin"]
    trigger = _busy_trigger(env["owner"])
    _enable(env, **export_job, trigger=trigger, approver_group_ids=[])
    _enable(env, **export_job, trigger=TRAFFIC, approver_group_ids=[])
    book = asyncio.run(db.get_diagnosis_runbook(trigger["runbook_id"]))
    reader = user_client(admin, "fix-read-host", features=REVIEW, read_groups=[env["group"]])
    no_alerts = user_client(admin, "fix-no-monitoring", features=["jobs", "jobs.approve"])
    for metric in ("cpu_percent", TRAFFIC["metric"]):
        alert = asyncio.run(db.create_monitoring_alert(host, None, "threshold", metric, "high"))
        direct = metric == TRAFFIC["metric"]
        assert asyncio.run(fix_matcher.match_pass()) == int(direct)
        initial = _ok(admin.get(INBOX))
        run = asyncio.run(db.create_diagnosis_run(book, {"id": host}, started_by="", alert_id=alert))
        assert asyncio.run(db.finish_diagnosis_step(run, 1, "pass", "busy"))
        assert asyncio.run(db.finish_diagnosis_run(run, "finished", "busy", "Device busy"))
        assert asyncio.run(fix_matcher.match_pass()) == int(not direct)
        [proposal] = _ok(admin.get(INBOX))
        if direct:
            assert initial == [proposal]  # supporting evidence cannot renew the plan
        path = f"/api/diagnosis/runs/{run}"
        assert _ok(reader.get(path))["fix_proposal"] == proposal
        assert _ok(reader.get(f"/api/monitoring/alerts/{alert}"))["fix_proposal"] == proposal
        assert not _ok(reader.get(INBOX))
        assert "fix_proposal" not in _ok(no_alerts.get(path)) and not _ok(no_alerts.get(INBOX))
        assert asyncio.run(db.acknowledge_monitoring_alert(alert, "lab-operator"))
        assert "fix_proposal" not in _ok(reader.get(path)) and not _ok(admin.get(INBOX))


def test_no_backfill_conflict_or_missing_session_library(env, export_job, monkeypatch):
    host = env["host"]

    def raise_alert(key):
        return asyncio.run(db.create_monitoring_alert(host, None, "threshold", TRAFFIC["metric"], "high", dedup_key=key))

    old = raise_alert("old")
    _enable(env, **export_job, trigger=TRAFFIC, approver_group_ids=[])
    assert raise_alert("old") == old
    assert not asyncio.run(db.fix_event_batch())
    raise_alert("missing-library")
    monkeypatch.setattr(ops.netflow_enable, "NETMIKO_AVAILABLE", False)
    assert asyncio.run(fix_matcher.match_pass()) == 0
    monkeypatch.setattr(ops.netflow_enable, "NETMIKO_AVAILABLE", True)
    _enable(env, **export_job, name="Competing rule", trigger=TRAFFIC, approver_group_ids=[])
    raise_alert("conflict")
    assert asyncio.run(fix_matcher.match_pass()) == 0
    assert not asyncio.run(db.fix_event_batch()) and not _ok(env["admin"].get(INBOX))


def test_burst_budget_across_servers_and_no_catch_up(env, export_job):
    _enable(env, **export_job, trigger=TRAFFIC, approver_group_ids=[])

    async def burst():
        for number in range(1, 62):
            host = await db.add_host(env["group"], f"burst-{number}", f"198.51.100.{number}", address_confirmed=True)
            await db.create_monitoring_alert(host, None, "threshold", TRAFFIC["metric"], "high")
        return await _two_servers()

    assert asyncio.run(burst()) == 60
    notices = _ok(env["admin"].get(INBOX))
    assert len(notices) == len({n["host_id"] for n in notices}) == 60
    assert asyncio.run(fix_matcher.match_pass()) == 0
    assert not asyncio.run(db.fix_event_batch())


def test_suppressed_device_changed_rule_and_reused_port(env):
    host = env["host"]
    url = _enable(env, approver_group_ids=[])
    silence = asyncio.run(db.create_alert_suppression("Lab work", "2099-01-01 00:00:00", host_id=host))
    asyncio.run(_raise_port(host))
    asyncio.run(db.delete_alert_suppression(silence))
    assert asyncio.run(fix_matcher.match_pass()) == 0
    asyncio.run(_raise_port(host, port="GigabitEthernet1/0/8", index=8))
    _ok(_switch(env["owner"], url, 2, False))
    _ok(_switch(env["owner"], url, 3, True))
    assert asyncio.run(fix_matcher.match_pass()) == 0
    asyncio.run(_raise_port(host, port="GigabitEthernet1/0/9", index=9))
    asyncio.run(db.upsert_interface_stats_batch([(host, 9, "GigabitEthernet1/0/10", 1000, 0, 0)]))
    assert asyncio.run(fix_matcher.match_pass()) == 0
    assert not _ok(env["admin"].get(INBOX))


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
