"""Fixing failed host compliance rules (netcontrol.routes.compliance_remediation).

``GET /api/compliance/remediation/hosts`` lists the hosts whose latest scan
fails a rule; ``POST /api/compliance/remediate-bulk`` fixes it on the chosen
hosts as a background job; ``POST /api/compliance/remediate`` fixes one
host. Device I/O is replaced: ``_push_config_to_device`` records the push,
``_evaluate_host_compliance`` returns a canned re-scan. Every name and
address here is invented.
"""

from __future__ import annotations

import asyncio
import json
import threading

import netcontrol.routes.compliance as compliance_module
import netcontrol.routes.compliance_remediation as remediation_module
import pytest
import routes.database as db_module

from mcp_helpers import CsrfClient, admin_client, user_client

HOSTS = "/api/compliance/remediation/hosts"
RULES = "/api/compliance/remediation/rules"
BULK = "/api/compliance/remediate-bulk"
SINGLE = "/api/compliance/remediate"

RULES_OF_PROFILE = [
    {
        "name": "HTTP off",
        "type": "must_contain",
        "pattern": "no ip http server",
        "remediation": ["no ip http server"],
        "remediation_description": "Turns off the HTTP server.",
        "remediation_impact": "The web UI over HTTP stops.",
        "remediation_risk": "medium",
    },
    {
        "name": "VTY ssh",
        "type": "must_contain",
        "pattern": "transport input ssh",
        "remediation": ["line vty 0 4", "transport input ssh"],
        "remediation_risk": "high",
    },
    {"name": "NTP", "type": "must_contain", "pattern": "ntp server", "remediation": ["ntp server 192.0.2.50"]},
    {"name": "Manual", "type": "must_contain", "pattern": "banner motd"},
]


def _findings(failing: set[str]) -> str:
    return json.dumps(
        [{"name": r["name"], "passed": r["name"] not in failing, "detail": "Missing"} for r in RULES_OF_PROFILE]
    )


async def _scan(profile_id: int, host_id: int, failing: set[str]) -> int:
    return await db_module.create_compliance_scan_result(
        assignment_id=None,
        profile_id=profile_id,
        host_id=host_id,
        status="non-compliant" if failing else "compliant",
        total_rules=len(RULES_OF_PROFILE),
        passed_rules=len(RULES_OF_PROFILE) - len(failing),
        failed_rules=len(failing),
        findings=_findings(failing),
    )


async def _seed() -> dict:
    admin = await db_module.get_user_by_username("admin")
    cred = await db_module.create_credential("fix-cred", "fixuser", "x", owner_id=admin["id"])
    group_a = await db_module.create_group("fix-group-a")
    group_b = await db_module.create_group("fix-group-b")
    a1 = await db_module.add_host(group_a, "fix-a1", "192.0.2.21")
    a2 = await db_module.add_host(group_a, "fix-a2", "192.0.2.22")
    b1 = await db_module.add_host(group_b, "fix-b1", "198.51.100.21")
    profile_id = await db_module.create_compliance_profile("fix-profile", rules=json.dumps(RULES_OF_PROFILE))
    every = {"HTTP off", "VTY ssh", "NTP", "Manual"}
    results = {
        "a1": await _scan(profile_id, a1, every),
        "a2": await _scan(profile_id, a2, every - {"HTTP off"}),
        "b1": await _scan(profile_id, b1, every),
    }
    await db_module.create_config_backup(
        None,
        a1,
        "hostname fix-a1\nip http server\nsnmp-server community s3cret RO\nline vty 0 4\n transport input telnet\n",
    )
    return {
        "cred": cred,
        "groups": {"a": group_a, "b": group_b},
        "hosts": {"a1": a1, "a2": a2, "b1": b1},
        "profile_id": profile_id,
        "results": results,
    }


@pytest.fixture
def env(monkeypatch, request) -> dict:
    api = admin_client(monkeypatch, request)
    ctx = asyncio.run(_seed())
    ctx["api"] = api
    pushes: list[dict] = []

    async def fake_push(host, credentials, commands, *, save=True):
        pushes.append({"host_id": host["id"], "commands": list(commands), "save": save})
        return "config output"

    async def fake_rescan(host, profile, credentials, **_kw):
        # fix-a1 is fixed by the push; every other host still fails.
        failing = {"VTY ssh"} if host["hostname"] == "fix-a1" else {"HTTP off", "VTY ssh"}
        return {
            "status": "non-compliant",
            "total_rules": 4,
            "passed_rules": 4 - len(failing),
            "failed_rules": len(failing),
            "findings": _findings(failing),
            "config_snippet": "",
        }

    monkeypatch.setattr(remediation_module, "_push_config_to_device", fake_push)
    monkeypatch.setattr(compliance_module, "_evaluate_host_compliance", fake_rescan)
    ctx["pushes"] = pushes
    return ctx


def _wait(api: CsrfClient, job_id: str) -> dict:
    job: dict = {}
    for _ in range(400):
        resp = api.get(f"/api/compliance/remediation-jobs/{job_id}")
        assert resp.status_code == 200, resp.text
        job = resp.json()
        if job["status"] != "running":
            break
        threading.Event().wait(0.01)
    return job


def _bulk(api: CsrfClient, env: dict, host_keys: list[str], **extra):
    body = {
        "profile_id": env["profile_id"],
        "rule_name": "HTTP off",
        "host_ids": [env["hosts"][k] for k in host_keys],
        "credential_id": env["cred"],
        **extra,
    }
    return api.post(BULK, json=body)


def _audit(action: str) -> list[dict]:
    events = asyncio.run(db_module.get_audit_events(limit=100, category="compliance"))
    return [e for e in events if e["action"] == action]


# ── Listing ──────────────────────────────────────────────────────────────────


def test_hosts_lists_only_hosts_whose_latest_scan_fails_the_rule(env):
    resp = env["api"].get(HOSTS, params={"profile_id": env["profile_id"], "rule_name": "HTTP off"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [h["hostname"] for h in body["hosts"]] == ["fix-a1", "fix-b1"]
    assert body["rule"]["remediation_risk"] == "medium"
    assert body["rule"]["remediation_description"] == "Turns off the HTTP server."
    assert body["can_edit_commands"] is True
    a1, b1 = body["hosts"]
    assert a1["writable"] is True and a1["result_id"] == env["results"]["a1"] and a1["detail"] == "Missing"
    assert a1["config_lines"] == ["ip http server"]
    assert b1["config_lines"] is None  # no backup


def test_hosts_masks_secrets_in_config_lines(env):
    resp = env["api"].get(HOSTS, params={"profile_id": env["profile_id"], "rule_name": "VTY ssh"})
    a1 = next(h for h in resp.json()["hosts"] if h["hostname"] == "fix-a1")
    assert a1["config_lines"] == ["line vty 0 4", " transport input telnet"]
    community = {"name": "c", "type": "must_not_contain", "pattern": "snmp-server community", "remediation": ["x"]}
    lines = remediation_module.related_config_lines(community, "snmp-server community s3cret RO\n")
    assert "s3cret" not in "\n".join(remediation_module.mask_lines(lines))


def test_rules_lists_fixable_rules_with_guidance_and_placeholders(env):
    resp = env["api"].get(RULES, params={"profile_id": env["profile_id"]})
    assert resp.status_code == 200, resp.text
    rules = {r["name"]: r for r in resp.json()["rules"]}
    assert set(rules) == {"HTTP off", "VTY ssh", "NTP"}
    assert rules["NTP"]["remediation_needs_edit"] is True
    assert rules["NTP"]["remediation_placeholders"] == ["192.0.2.50"]
    assert rules["VTY ssh"]["remediation_risk"] == "high"


# ── Bulk ─────────────────────────────────────────────────────────────────────


def test_bulk_fixes_only_the_chosen_hosts(env):
    started = _bulk(env["api"], env, ["a1"])
    assert started.status_code == 202, started.text
    job = _wait(env["api"], started.json()["job_id"])
    assert job["status"] == "completed", job
    assert env["pushes"] == [{"host_id": env["hosts"]["a1"], "commands": ["no ip http server"], "save": True}]
    result = job["result"]
    assert result["applied"] == 1 and result["hosts_total"] == 1
    row = result["results"][0]
    assert row["outcome"] == "applied" and row["rule_now_passes"] is True and row["rescan_id"]
    applied = _audit("remediate.applied")
    assert any(f"host_id={env['hosts']['a1']}" in e["detail"] and "saved=true" in e["detail"] for e in applied)


def test_bulk_reports_still_failing_skipped_and_passes_save_flag(env):
    started = _bulk(env["api"], env, ["a2", "b1"], save_config=False)
    assert started.status_code == 202, started.text
    job = _wait(env["api"], started.json()["job_id"])
    rows = {r["hostname"]: r for r in job["result"]["results"]}
    # fix-a2's latest scan passes the rule: skipped, never pushed.
    assert rows["fix-a2"]["outcome"] == "skipped"
    assert rows["fix-b1"]["outcome"] == "still_failing"
    assert env["pushes"] == [{"host_id": env["hosts"]["b1"], "commands": ["no ip http server"], "save": False}]
    assert job["progress"]["skipped"] == 1 and job["progress"]["still_failing"] == 1
    assert _audit("remediate.skipped")


def test_bulk_high_risk_needs_acknowledgement(env):
    body = {"rule_name": "VTY ssh"}
    refused = _bulk(env["api"], env, ["a1"], **body)
    assert refused.status_code == 400 and "high risk" in refused.text
    assert env["pushes"] == []
    started = _bulk(env["api"], env, ["a1"], acknowledge_risk=True, **body)
    assert started.status_code == 202, started.text
    _wait(env["api"], started.json()["job_id"])
    assert env["pushes"][0]["commands"] == ["line vty 0 4", "transport input ssh"]


def test_bulk_refuses_example_values_until_edited(env):
    refused = _bulk(env["api"], env, ["a1"], rule_name="NTP")
    assert refused.status_code == 400 and "192.0.2.50" in refused.text
    started = _bulk(env["api"], env, ["a1"], rule_name="NTP", commands=["ntp server ntp1.corp.invalid"])
    assert started.status_code == 202, started.text
    _wait(env["api"], started.json()["job_id"])
    assert env["pushes"][0]["commands"] == ["ntp server ntp1.corp.invalid"]
    assert any("edited=true" in e["detail"] for e in _audit("remediate.applied"))


def test_edited_commands_need_deployments_write(env):
    user = user_client(env["api"], "fix-editor", features=["compliance", "compliance.write"])
    cred = asyncio.run(_scope_user_cred("fix-editor"))
    edited = _bulk(user, {**env, "cred": cred}, ["a1"], commands=["no ip http server", "no ip http secure-server"])
    assert edited.status_code == 403 and "deployments.write" in edited.text
    rules = user.get(RULES, params={"profile_id": env["profile_id"]}).json()
    assert rules["can_edit_commands"] is False
    # The rule's own commands are fine for the same user.
    plain = _bulk(user, {**env, "cred": cred}, ["a1"])
    assert plain.status_code == 202, plain.text
    deployer = user_client(
        env["api"], "fix-deployer", features=["compliance", "compliance.write", "deployments", "deployments.write"]
    )
    cred2 = asyncio.run(_scope_user_cred("fix-deployer"))
    allowed = _bulk(
        deployer, {**env, "cred": cred2}, ["a1"], commands=["no ip http server", "no ip http secure-server"]
    )
    assert allowed.status_code == 202, allowed.text


async def _scope_user_cred(username: str) -> int:
    user = await db_module.get_user_by_username(username)
    if user is None:
        return 0
    return await db_module.create_credential(f"{username}-cred", "u", "x", owner_id=user["id"])


def test_scoped_caller_cannot_fix_unwritable_hosts(env):
    user = user_client(
        env["api"],
        "fix-scoped",
        features=["compliance", "compliance.write"],
        read_groups=[env["groups"]["b"]],
        write_groups=[env["groups"]["a"]],
    )
    cred = asyncio.run(_scope_user_cred("fix-scoped"))
    listed = user.get(HOSTS, params={"profile_id": env["profile_id"], "rule_name": "HTTP off"}).json()["hosts"]
    assert {h["hostname"]: h["writable"] for h in listed} == {"fix-a1": True, "fix-b1": False}
    refused = _bulk(user, {**env, "cred": cred}, ["a1", "b1"])
    assert refused.status_code == 403
    assert env["pushes"] == []
    started = _bulk(user, {**env, "cred": cred}, ["a1"])
    assert started.status_code == 202, started.text
    # The job's hosts are all readable to the caller, so it may poll it (the
    # user's client is not entered, so the job itself is not awaited here).
    job_id = started.json()["job_id"]
    assert user.get(f"/api/compliance/remediation-jobs/{job_id}").status_code == 200
    narrow = user_client(env["api"], "fix-narrow-2", features=["compliance"], read_groups=[env["groups"]["b"]])
    assert narrow.get(f"/api/compliance/remediation-jobs/{job_id}").status_code == 404


def test_scoped_caller_does_not_see_other_groups_hosts(env):
    user = user_client(
        env["api"], "fix-narrow", features=["compliance", "compliance.write"], write_groups=[env["groups"]["a"]]
    )
    listed = user.get(HOSTS, params={"profile_id": env["profile_id"], "rule_name": "HTTP off"}).json()["hosts"]
    assert [h["hostname"] for h in listed] == ["fix-a1"]
    cred = asyncio.run(_scope_user_cred("fix-narrow"))
    assert _bulk(user, {**env, "cred": cred}, ["b1"]).status_code == 404


# ── Single host ──────────────────────────────────────────────────────────────


def test_single_dry_run_returns_guidance(env):
    body = {"result_id": env["results"]["a1"], "rule_name": "HTTP off", "credential_id": env["cred"]}
    resp = env["api"].post(SINGLE, json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["dry_run"] is True and data["commands"] == ["no ip http server"]
    assert data["guidance"]["remediation_risk"] == "medium" and data["save_config"] is True
    assert env["pushes"] == []


def test_single_live_push_without_save(env):
    body = {
        "result_id": env["results"]["a1"],
        "rule_name": "HTTP off",
        "credential_id": env["cred"],
        "dry_run": False,
        "save_config": False,
    }
    resp = env["api"].post(SINGLE, json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["rule_now_passes"] is True and data["rescan_id"] and data["output"] == "config output"
    assert env["pushes"] == [{"host_id": env["hosts"]["a1"], "commands": ["no ip http server"], "save": False}]


def test_single_refuses_example_values_and_passing_rules(env):
    ntp = {"result_id": env["results"]["a1"], "rule_name": "NTP", "credential_id": env["cred"], "dry_run": False}
    assert env["api"].post(SINGLE, json=ntp).status_code == 400
    passing = {"result_id": env["results"]["a2"], "rule_name": "HTTP off", "credential_id": env["cred"]}
    assert env["api"].post(SINGLE, json=passing).status_code == 400
    manual = {"result_id": env["results"]["a1"], "rule_name": "Manual", "credential_id": env["cred"]}
    assert env["api"].post(SINGLE, json=manual).status_code == 400
    assert env["pushes"] == []


def test_single_push_failure_is_generic(env, monkeypatch):
    async def broken_push(*_a, **_kw):
        raise RuntimeError("device said secret-detail")

    monkeypatch.setattr(remediation_module, "_push_config_to_device", broken_push)
    body = {
        "result_id": env["results"]["a1"],
        "rule_name": "HTTP off",
        "credential_id": env["cred"],
        "dry_run": False,
    }
    resp = env["api"].post(SINGLE, json=body)
    assert resp.status_code == 500 and "secret-detail" not in resp.text
    assert any("error=RuntimeError" in e["detail"] for e in _audit("remediate.failed"))
