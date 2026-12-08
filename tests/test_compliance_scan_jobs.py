"""Host compliance scans run as background jobs.

``POST /api/compliance/scan-bulk`` and
``POST /api/compliance/assignments/{id}/scan-now`` validate in the request
(profile, credential ownership, hosts), then return ``202 {job_id}``; the
scan runs in the background and is polled at
``GET /api/compliance/scans/{job_id}``. Device I/O is replaced by patching
``_evaluate_host_compliance``.
"""

from __future__ import annotations

import asyncio
import threading

import netcontrol.app as app_module
import netcontrol.routes.compliance as compliance_module
import pytest
import routes.database as db_module
from netcontrol.routes import background_jobs


class _CsrfClient:
    def __init__(self, client, csrf):
        self._c, self._headers = client, {"X-CSRF-Token": csrf}

    def get(self, url, **kw):
        return self._c.get(url, **kw)

    def post(self, url, **kw):
        return self._c.post(url, headers=self._headers, **kw)


def _err_message(resp) -> str:
    body = resp.json()
    return (body.get("error") or {}).get("message") or body.get("detail") or ""


async def _seed() -> dict:
    admin = await db_module.get_user_by_username("admin")
    cred = await db_module.create_credential("scan-cred", "scanuser", "x", owner_id=admin["id"])
    unowned_cred = await db_module.create_credential("unowned-cred", "nobody", "x")
    group_id = await db_module.create_group("scan-group")
    empty_group_id = await db_module.create_group("scan-empty-group")
    host_ids = [await db_module.add_host(group_id, f"scan-sw{i}", f"192.0.2.{10 + i}") for i in range(1, 4)]
    profile_id = await db_module.create_compliance_profile("scan-profile", rules="[]")
    assignment_id = await db_module.create_compliance_assignment(profile_id, group_id, cred)
    empty_assignment_id = await db_module.create_compliance_assignment(profile_id, empty_group_id, cred)
    # The credential check runs before the host lookup, so its group may be empty.
    other_group_id = await db_module.create_group("scan-other-group")
    unowned_assignment_id = await db_module.create_compliance_assignment(profile_id, other_group_id, unowned_cred)
    return {
        "cred": cred,
        "unowned_cred": unowned_cred,
        "host_ids": host_ids,
        "profile_id": profile_id,
        "assignment_id": assignment_id,
        "empty_assignment_id": empty_assignment_id,
        "unowned_assignment_id": unowned_assignment_id,
    }


@pytest.fixture
def scan_env(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-compliance-scan-jobs")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")
    compliance_module._running_assignment_scans.clear()

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    assert resp.status_code == 200, resp.text
    ctx = asyncio.run(_seed())
    ctx["api"] = _CsrfClient(client, resp.json().get("csrf_token", ""))
    return ctx


def _fake_evaluator(monkeypatch, *, fail_hostname: str | None = None, gate: threading.Event | None = None):
    """Patch the device evaluator: ``scan-sw1`` passes, the rest fail one rule.

    ``fail_hostname`` raises instead; with ``gate``, every host but the
    first waits until the gate is set.
    """

    async def fake(host, profile, credentials, **_kw):
        if gate is not None and host["hostname"] != "scan-sw1":
            # The gate is set from the test thread, not the app's event loop.
            await asyncio.to_thread(gate.wait, 30)
        if host["hostname"] == fail_hostname:
            raise RuntimeError("simulated connection failure")
        ok = host["hostname"] == "scan-sw1"
        return {
            "status": "compliant" if ok else "non-compliant",
            "total_rules": 2,
            "passed_rules": 2 if ok else 1,
            "failed_rules": 0 if ok else 1,
            "findings": "[]",
            "config_snippet": "",
        }

    monkeypatch.setattr(compliance_module, "_evaluate_host_compliance", fake)


def _wait_for_job(api, job_id: str) -> dict:
    job: dict = {}
    for _ in range(400):
        resp = api.get(f"/api/compliance/scans/{job_id}")
        assert resp.status_code == 200, resp.text
        job = resp.json()
        if job["status"] != "running":
            break
        threading.Event().wait(0.01)
    return job


def _audit_actions() -> list[dict]:
    return asyncio.run(db_module.get_audit_events(limit=50, category="compliance"))


def test_bulk_scan_returns_job_and_completes_with_results(scan_env, monkeypatch):
    _fake_evaluator(monkeypatch)
    api = scan_env["api"]
    started = api.post(
        "/api/compliance/scan-bulk",
        json={
            "profile_id": scan_env["profile_id"],
            "credential_id": scan_env["cred"],
            "host_ids": scan_env["host_ids"],
        },
    )
    assert started.status_code == 202, started.text
    body = started.json()
    assert body["status"] == "running" and body["job_id"]

    job = _wait_for_job(api, body["job_id"])
    assert job["status"] == "completed", job
    assert job["kind"] == "compliance-scan"
    progress = job["progress"]
    assert progress == {
        "hosts_total": 3,
        "hosts_done": 3,
        "violations": 2,
        "errors": 0,
        "profile_id": scan_env["profile_id"],
        "profile_name": "scan-profile",
        "assignment_id": None,
    }
    result = job["result"]
    assert result["hosts_scanned"] == 3 and result["violations"] == 2 and result["errors"] == 0
    assert "assignment_id" not in result
    rows = {r["hostname"]: r for r in result["results"]}
    assert set(rows) == {"scan-sw1", "scan-sw2", "scan-sw3"}
    assert rows["scan-sw1"]["status"] == "compliant" and rows["scan-sw1"]["passed_rules"] == 2
    assert rows["scan-sw2"]["status"] == "non-compliant" and rows["scan-sw2"]["failed_rules"] == 1
    for row in result["results"]:
        assert set(row) == {
            "host_id",
            "hostname",
            "status",
            "passed_rules",
            "failed_rules",
            "total_rules",
            "result_id",
            "error",
        }
        assert isinstance(row["result_id"], int)
        assert row["error"] is None

    audit = [e for e in _audit_actions() if e["action"] == "scan.bulk"]
    assert audit and "hosts_scanned=3" in audit[0]["detail"] and "scope=selected" in audit[0]["detail"]
    assert audit[0]["user"] == "admin"


def test_bulk_scan_counts_host_exception_as_error(scan_env, monkeypatch):
    _fake_evaluator(monkeypatch, fail_hostname="scan-sw2")
    api = scan_env["api"]
    started = api.post(
        "/api/compliance/scan-bulk",
        json={
            "profile_id": scan_env["profile_id"],
            "credential_id": scan_env["cred"],
            "host_ids": scan_env["host_ids"][:2],
        },
    )
    assert started.status_code == 202, started.text
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["error"] is None
    result = job["result"]
    assert result["hosts_scanned"] == 2 and result["errors"] == 1 and result["violations"] == 0
    failed = next(r for r in result["results"] if r["hostname"] == "scan-sw2")
    assert failed["status"] == "error" and failed["result_id"] is None and failed["total_rules"] == 0
    assert failed["error"] == "simulated connection failure"
    assert job["progress"]["errors"] == 1 and job["progress"]["hosts_done"] == 2


def test_unreadable_host_reports_its_reason_everywhere(scan_env, monkeypatch):
    """A host whose configuration cannot be read gets an ``error`` result;
    the job, the result list, the result and the host status all say why."""

    async def refuse(host, credentials, **_kw):
        if host["hostname"] == "scan-sw1":
            raise RuntimeError("Authentication to device failed")
        raise TimeoutError

    monkeypatch.setattr(compliance_module, "get_device_config", refuse)
    api = scan_env["api"]
    started = api.post(
        "/api/compliance/scan-bulk",
        json={
            "profile_id": scan_env["profile_id"],
            "credential_id": scan_env["cred"],
            "host_ids": scan_env["host_ids"][:2],
        },
    )
    assert started.status_code == 202, started.text
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["status"] == "completed", job
    rows = {r["hostname"]: r for r in job["result"]["results"]}
    assert rows["scan-sw1"]["status"] == "error" and isinstance(rows["scan-sw1"]["result_id"], int)
    assert rows["scan-sw1"]["error"] == "Authentication to device failed"
    assert rows["scan-sw2"]["error"] == "Timed out after 300s connecting to 192.0.2.12"

    listed = {r["hostname"]: r for r in api.get("/api/compliance/results").json()}
    assert listed["scan-sw1"]["error"] == "Authentication to device failed"
    one = api.get(f"/api/compliance/results/{rows['scan-sw1']['result_id']}").json()
    assert one["error"] == "Authentication to device failed"

    status = {r["hostname"]: r for r in api.get("/api/compliance/status").json()}
    assert status["scan-sw1"]["status"] == "error"
    assert status["scan-sw1"]["error"] == "Authentication to device failed"
    assert "findings" not in status["scan-sw1"]

    single = api.post(
        "/api/compliance/scan",
        json={
            "host_id": scan_env["host_ids"][0],
            "profile_id": scan_env["profile_id"],
            "credential_id": scan_env["cred"],
        },
    )
    assert single.status_code == 200, single.text
    assert single.json()["status"] == "error"
    assert single.json()["error"] == "Authentication to device failed"


def test_scan_error_reason():
    reason = compliance_module.scan_error_reason
    assert reason({"status": "compliant", "findings": "[]"}) is None
    assert reason({"status": "non-compliant", "findings": '[{"passed": false, "detail": "Missing: x"}]'}) is None
    assert reason(compliance_module._capture_error_result("no route to host")) == "no route to host"
    # A message-less exception still names itself; a result without a reason says so.
    assert compliance_module._exception_text(ConnectionResetError()) == "ConnectionResetError"
    for findings in ("[]", "not json", None, '[{"passed": false, "detail": ""}]'):
        assert reason({"status": "error", "findings": findings}) == compliance_module._NO_ERROR_REASON


def test_scan_now_reports_progress_refuses_overlap_and_completes(scan_env, monkeypatch):
    gate = threading.Event()
    _fake_evaluator(monkeypatch, gate=gate)
    api = scan_env["api"]
    assignment_id = scan_env["assignment_id"]

    started = api.post(f"/api/compliance/assignments/{assignment_id}/scan-now")
    assert started.status_code == 202, started.text
    job_id = started.json()["job_id"]
    assert started.json()["status"] == "running"

    try:
        # The first host finishes; the others wait on the gate.
        job: dict = {}
        for _ in range(400):
            job = api.get(f"/api/compliance/scans/{job_id}").json()
            if job["progress"]["hosts_done"] >= 1:
                break
            threading.Event().wait(0.01)
        assert job["status"] == "running"
        assert job["progress"]["hosts_done"] == 1 and job["progress"]["hosts_total"] == 3
        assert job["progress"]["assignment_id"] == assignment_id

        again = api.post(f"/api/compliance/assignments/{assignment_id}/scan-now")
        assert again.status_code == 409, again.text
    finally:
        gate.set()

    job = _wait_for_job(api, job_id)
    assert job["status"] == "completed", job
    result = job["result"]
    assert result["assignment_id"] == assignment_id
    assert result["hosts_scanned"] == 3 and result["violations"] == 2 and result["errors"] == 0
    assert len(result["results"]) == 3

    assignment = asyncio.run(db_module.get_compliance_assignment(assignment_id))
    assert assignment["last_scan_at"]
    audit = [e for e in _audit_actions() if e["action"] == "assignment.scan_now"]
    assert audit and f"assignment_id={assignment_id}" in audit[0]["detail"]

    # The guard is released once the job finishes.
    rerun = api.post(f"/api/compliance/assignments/{assignment_id}/scan-now")
    assert rerun.status_code == 202, rerun.text
    assert _wait_for_job(api, rerun.json()["job_id"])["status"] == "completed"


def test_unknown_and_meraki_job_ids_are_404(scan_env):
    api = scan_env["api"]
    missing = api.get("/api/compliance/scans/nope")
    assert missing.status_code == 404
    assert _err_message(missing) == "Scan job not found (it may have expired)"

    meraki_job = background_jobs.create_job("meraki-compliance-scan")
    assert api.get(f"/api/compliance/scans/{meraki_job['job_id']}").status_code == 404
    host_job = background_jobs.create_job("compliance-scan")
    assert api.get(f"/api/compliance/meraki/scans/{host_job['job_id']}").status_code == 404
    assert api.get(f"/api/compliance/scans/{host_job['job_id']}").status_code == 200


def test_validation_errors_are_returned_synchronously(scan_env, monkeypatch):
    _fake_evaluator(monkeypatch)
    api = scan_env["api"]
    bulk = "/api/compliance/scan-bulk"

    unknown_profile = api.post(bulk, json={"profile_id": 999999, "credential_id": scan_env["cred"]})
    assert unknown_profile.status_code == 404

    no_hosts = api.post(
        bulk,
        json={"profile_id": scan_env["profile_id"], "credential_id": scan_env["cred"], "host_ids": [999999]},
    )
    assert no_hosts.status_code == 400 and _err_message(no_hosts) == "No hosts found to scan"

    denied = api.post(bulk, json={"profile_id": scan_env["profile_id"], "credential_id": scan_env["unowned_cred"]})
    assert denied.status_code == 403
    missing_cred = api.post(bulk, json={"profile_id": scan_env["profile_id"], "credential_id": 999999})
    assert missing_cred.status_code == 404 and _err_message(missing_cred) == "Credential not found"

    assert api.post("/api/compliance/assignments/999999/scan-now").status_code == 404
    empty = api.post(f"/api/compliance/assignments/{scan_env['empty_assignment_id']}/scan-now")
    assert empty.status_code == 400 and _err_message(empty) == "No hosts in the assigned group"
    denied_now = api.post(f"/api/compliance/assignments/{scan_env['unowned_assignment_id']}/scan-now")
    assert denied_now.status_code == 403
    # A rejected scan-now leaves no overlap guard behind.
    assert scan_env["unowned_assignment_id"] not in compliance_module._running_assignment_scans


# ── Grouped assignment scan (POST /api/compliance/assignments/scan-bulk) ─────

_GROUP_SCAN = "/api/compliance/assignments/scan-bulk"


async def _seed_grouped(ctx: dict) -> dict:
    """A second scannable assignment (one host), a disabled one and one whose
    profile holds only Meraki rules."""
    group_id = await db_module.create_group("scan-second-group")
    await db_module.add_host(group_id, "scan-sw9", "198.51.100.9")
    second = await db_module.create_compliance_assignment(ctx["profile_id"], group_id, ctx["cred"])
    disabled_group_id = await db_module.create_group("scan-disabled-group")
    await db_module.add_host(disabled_group_id, "scan-sw8", "198.51.100.8")
    disabled = await db_module.create_compliance_assignment(ctx["profile_id"], disabled_group_id, ctx["cred"])
    await db_module.update_compliance_assignment(disabled, enabled=0)
    meraki_profile = await db_module.create_compliance_profile(
        "scan-meraki-only", rules='[{"name": "dhcp guard", "type": "meraki", "check": "dhcp_server_policy"}]'
    )
    meraki_only = await db_module.create_compliance_assignment(meraki_profile, group_id, ctx["cred"])
    return {"second": second, "disabled": disabled, "meraki_only": meraki_only}


def test_grouped_scan_runs_selected_assignments_as_one_job(scan_env, monkeypatch):
    _fake_evaluator(monkeypatch)
    api = scan_env["api"]
    extra = asyncio.run(_seed_grouped(scan_env))
    ids = [scan_env["assignment_id"], extra["second"], extra["disabled"], extra["meraki_only"]]

    started = api.post(_GROUP_SCAN, json={"assignment_ids": ids})
    assert started.status_code == 202, started.text
    body = started.json()
    assert body["status"] == "running" and body["assignments_total"] == 2
    reasons = {s["assignment_id"]: s["reason"] for s in body["skipped"]}
    assert reasons == {
        extra["disabled"]: "The assignment is disabled",
        extra["meraki_only"]: "The profile has only Meraki rules; scan it from the Meraki tab",
    }

    job = _wait_for_job(api, body["job_id"])
    assert job["status"] == "completed", job
    assert job["kind"] == "compliance-scan"
    progress = job["progress"]
    assert progress["bulk"] is True and progress["assignments_done"] == 2 and progress["assignments_total"] == 2
    assert progress["hosts_total"] == 4 and progress["hosts_done"] == 4
    assert progress["non_compliant"] == 3 and progress["errors"] == 0 and progress["running_assignments"] == []

    result = job["result"]
    assert result["bulk"] is True and result["assignments_scanned"] == 2 and result["assignments_failed"] == 0
    assert result["hosts_scanned"] == 4 and result["non_compliant"] == 3
    assert {s["assignment_id"] for s in result["skipped"]} == {extra["disabled"], extra["meraki_only"]}
    rows = {r["assignment_id"]: r for r in result["results"]}
    assert rows[scan_env["assignment_id"]]["status"] == "non-compliant"
    assert rows[scan_env["assignment_id"]]["hosts_scanned"] == 3
    assert rows[scan_env["assignment_id"]]["non_compliant"] == 2
    assert rows[scan_env["assignment_id"]]["profile_name"] == "scan-profile"
    assert rows[extra["second"]]["group_name"] == "scan-second-group"
    assert len(rows[extra["second"]]["results"]) == 1
    assert all(isinstance(h["result_id"], int) for h in rows[scan_env["assignment_id"]]["results"])

    for assignment_id in (scan_env["assignment_id"], extra["second"]):
        assert asyncio.run(db_module.get_compliance_assignment(assignment_id))["last_scan_at"]
    assert asyncio.run(db_module.get_compliance_assignment(extra["disabled"]))["last_scan_at"] is None
    assert compliance_module._running_assignment_scans == {}

    audit = [e for e in _audit_actions() if e["action"] == "assignment.scan_bulk"]
    assert audit and "scope=selected" in audit[0]["detail"] and "assignments=2 skipped=2" in audit[0]["detail"]


def test_grouped_scan_empty_list_runs_enabled_assignments_and_reports_skips(scan_env, monkeypatch):
    _fake_evaluator(monkeypatch)
    api = scan_env["api"]
    extra = asyncio.run(_seed_grouped(scan_env))

    started = api.post(_GROUP_SCAN, json={"assignment_ids": []})
    assert started.status_code == 202, started.text
    body = started.json()
    assert body["assignments_total"] == 2
    reasons = {s["assignment_id"]: s["reason"] for s in body["skipped"]}
    # Disabled assignments are not candidates at all with an empty list.
    assert extra["disabled"] not in reasons
    assert reasons[scan_env["empty_assignment_id"]] == "No hosts in the assigned group"
    assert reasons[scan_env["unowned_assignment_id"]] == "You can only use your own credentials"
    assert extra["meraki_only"] in reasons

    job = _wait_for_job(api, body["job_id"])
    assert job["status"] == "completed", job
    assert {r["assignment_id"] for r in job["result"]["results"]} == {scan_env["assignment_id"], extra["second"]}
    audit = [e for e in _audit_actions() if e["action"] == "assignment.scan_bulk"]
    assert audit and "scope=all" in audit[0]["detail"]


def test_grouped_scan_and_scan_now_never_overlap(scan_env, monkeypatch):
    gate = threading.Event()
    _fake_evaluator(monkeypatch, gate=gate)
    api = scan_env["api"]
    extra = asyncio.run(_seed_grouped(scan_env))
    assignment_id = scan_env["assignment_id"]

    first = api.post(f"/api/compliance/assignments/{assignment_id}/scan-now")
    assert first.status_code == 202, first.text
    try:
        # The running assignment is skipped; the other one still runs.
        grouped = api.post(_GROUP_SCAN, json={"assignment_ids": [assignment_id, extra["second"]]})
        assert grouped.status_code == 202, grouped.text
        assert grouped.json()["assignments_total"] == 1
        assert grouped.json()["skipped"][0]["reason"] == compliance_module._ASSIGNMENT_SCAN_RUNNING
        # Only running assignments named: 409.
        only_running = api.post(_GROUP_SCAN, json={"assignment_ids": [assignment_id]})
        assert only_running.status_code == 409, only_running.text
        # A grouped scan holds its assignments until each is done.
        assert compliance_module._running_assignment_scans.get(extra["second"]) in (
            grouped.json()["job_id"],
            None,
        )
    finally:
        gate.set()
    assert _wait_for_job(api, first.json()["job_id"])["status"] == "completed"
    assert _wait_for_job(api, grouped.json()["job_id"])["status"] == "completed"
    assert compliance_module._running_assignment_scans == {}

    # While a grouped scan runs, scan-now of one of its assignments is refused.
    gate.clear()
    try:
        grouped = api.post(_GROUP_SCAN, json={"assignment_ids": [assignment_id]})
        assert grouped.status_code == 202, grouped.text
        again = api.post(f"/api/compliance/assignments/{assignment_id}/scan-now")
        assert again.status_code == 409, again.text
    finally:
        gate.set()
    assert _wait_for_job(api, grouped.json()["job_id"])["status"] == "completed"
    assert compliance_module._running_assignment_scans == {}


def test_grouped_scan_validation(scan_env, monkeypatch):
    _fake_evaluator(monkeypatch)
    api = scan_env["api"]
    assert api.post(_GROUP_SCAN, json={"assignment_ids": [999999]}).status_code == 404
    # Nothing runnable: 400 with the first reason, no guard left behind.
    nothing = api.post(_GROUP_SCAN, json={"assignment_ids": [scan_env["empty_assignment_id"]]})
    assert nothing.status_code == 400 and _err_message(nothing) == "No hosts in the assigned group"
    assert compliance_module._running_assignment_scans == {}


def test_grouped_scan_reports_a_crashed_assignment_as_failed(scan_env, monkeypatch):
    _fake_evaluator(monkeypatch)
    api = scan_env["api"]
    extra = asyncio.run(_seed_grouped(scan_env))
    real_update = db_module.update_compliance_assignment_last_scan

    async def flaky(assignment_id):
        if assignment_id == extra["second"]:
            raise RuntimeError("simulated database failure")
        await real_update(assignment_id)

    monkeypatch.setattr(db_module, "update_compliance_assignment_last_scan", flaky)
    started = api.post(_GROUP_SCAN, json={"assignment_ids": [scan_env["assignment_id"], extra["second"]]})
    assert started.status_code == 202, started.text
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["status"] == "partial", job
    rows = {r["assignment_id"]: r for r in job["result"]["results"]}
    assert rows[extra["second"]]["status"] == "failed"
    assert "simulated" not in (rows[extra["second"]]["error"] or "")
    assert rows[scan_env["assignment_id"]]["status"] == "non-compliant"
    assert job["result"]["assignments_failed"] == 1
    assert compliance_module._running_assignment_scans == {}
