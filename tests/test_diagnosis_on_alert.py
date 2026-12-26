"""Diagnosis runbooks started by a new alert. SSH and ping are fakes; every
name and address is invented."""

from __future__ import annotations

import asyncio

import netcontrol.routes.alert_commands as alert_commands
import netcontrol.routes.command_runs as command_runs
import netcontrol.routes.diagnosis as diagnosis
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol.diagnosis_builtins import built_in_runbooks

from test_diagnosis_runner import (  # noqa: F401 - the fixtures
    admin,
    check,
    devices,
    lab,
    made,
    ping,
    pings,
    show,
)


@pytest.fixture
def raised(lab, monkeypatch):  # noqa: F811
    """The hook as the app sets it, turned on, with a service credential."""
    body = {"name": "svc", "username": "reader", "password": "invented-pass-1"}
    credential = made(lab.admin.post("/api/credentials", json=body))
    stored = asyncio.run(db.get_credential_raw(int(credential["id"])))

    async def service():
        return stored

    monkeypatch.setattr(alert_commands, "unattended_credential", service)
    monkeypatch.setattr(command_runs, "send_refusal", lambda host, credential, *, deferred: None)
    monkeypatch.setitem(state.MONITORING_CONFIG, "diagnosis_on_alert_raise", True)
    monkeypatch.setattr(db_monitoring, "_alert_raised_hook", diagnosis.on_alert_raised)
    monkeypatch.setattr(diagnosis, "_raised_gate", asyncio.Semaphore(alert_commands.RAISED_AT_ONCE))
    monkeypatch.setattr(diagnosis, "_raised_starts", {})
    monkeypatch.setattr(diagnosis, "_raised_tasks", set())
    return lab


async def alert(host_id: int, metric: str = "cpu", **fields) -> int:
    return await db.create_monitoring_alert(
        host_id, None, "threshold", metric, "CPU 95%", severity="critical", **fields
    )


async def settle() -> None:
    await asyncio.gather(*diagnosis._raised_tasks)


async def runs_of(alert_id: int) -> list[dict]:
    return await db.list_diagnosis_runs(alert_id=alert_id)


async def test_a_named_alert_runs_the_runbook_and_keeps_its_finding(raised, devices):  # noqa: F811
    by_metric = raised.runbook(check(), on_alerts=["CPU"])
    raised.runbook(check(), name="Not named", on_alerts=["memory"])
    raised.runbook(check(), name="Names none")
    alert_id = await alert(raised.host)
    await settle()
    (run,) = await runs_of(alert_id)
    assert (run["runbook_id"], run["status"], run["started_by"]) == (by_metric, "finished", "")
    assert run["finding_text"] and devices.sent
    shown = raised.admin.get(f"/api/diagnosis/runs?alert_id={alert_id}").json()["runs"]
    assert [r["finding_text"] for r in shown] == [run["finding_text"]]


async def test_a_type_and_a_rule_name_start_it_too(raised):
    raised.runbook(check(), name="By type", on_alerts=["threshold"])
    rule_id = await db.create_alert_rule(name="Busy core", metric="cpu", value=90)
    raised.runbook(check(), name="By rule", on_alerts=["busy  CORE"])
    alert_id = await alert(raised.host, rule_id=rule_id)
    await settle()
    assert sorted(r["runbook_name"] for r in await runs_of(alert_id)) == ["By rule", "By type"]


async def test_nothing_starts_while_the_setting_is_off(raised, devices, monkeypatch):  # noqa: F811
    assert state.MONITORING_DEFAULTS["diagnosis_on_alert_raise"] is False
    monkeypatch.setitem(state.MONITORING_CONFIG, "diagnosis_on_alert_raise", False)
    raised.runbook(check(), on_alerts=["cpu"])
    alert_id = await alert(raised.host)
    await settle()
    assert await runs_of(alert_id) == [] and devices.sent == []


async def test_a_repeated_alert_starts_no_second_run(raised):
    raised.runbook(check(), on_alerts=["cpu"])
    first = await alert(raised.host)
    await settle()
    assert await alert(raised.host) == first
    await settle()
    assert len(await runs_of(first)) == 1


async def test_a_burst_is_held_to_the_limits_and_says_why(raised, devices):  # noqa: F811
    raised.runbook(check(), on_alerts=["threshold"])
    ids = [await alert(raised.host, f"m{n}") for n in range(alert_commands.RAISED_PER_HOST + 2)]
    await settle()
    runs = [(await runs_of(i))[0] for i in ids]
    over = runs[alert_commands.RAISED_PER_HOST :]
    assert {(r["status"], r["finding_text"]) for r in over} == {("skipped", diagnosis.OVER_LIMIT)}
    # Within the limit: run, or not run because the runbook was still going on.
    within = runs[: alert_commands.RAISED_PER_HOST]
    assert any(r["status"] == "finished" for r in within)
    assert {r["finding_text"] for r in within if r["status"] == "skipped"} <= {diagnosis.ALREADY_RUNNING}
    assert len(devices.sent) == sum(r["status"] == "finished" for r in within)
    detail = await db.get_diagnosis_run(over[0]["id"])
    assert [s["result"] for s in detail["steps"]] == ["skipped"]


async def test_a_full_queue_skips_and_says_why(raised, devices, monkeypatch):  # noqa: F811
    monkeypatch.setattr(alert_commands, "RAISED_WAITING", 0)
    raised.runbook(check(), on_alerts=["cpu"])
    (run,) = await runs_of(await alert(raised.host))
    assert run["finding_text"] == diagnosis.OVER_LIMIT and devices.sent == []


async def test_a_suppressed_device_is_not_contacted(raised, devices, pings):  # noqa: F811
    raised.runbook(check(), ping(), on_alerts=["cpu"])
    await db.create_alert_suppression("Quiet", host_id=raised.host, ends_at="2999-01-01 00:00:00")
    alert_id = await alert(raised.host)
    await settle()
    (run,) = await runs_of(alert_id)
    assert (run["status"], run["finding_text"]) == ("skipped", diagnosis.SUPPRESSED)
    assert devices.sent == []


async def test_no_service_credential_says_why_and_a_runbook_without_sign_in_still_runs(
    raised,
    devices,  # noqa: F811
    monkeypatch,
):
    async def none():
        return None

    monkeypatch.setattr(alert_commands, "unattended_credential", none)
    raised.runbook(show("show version"), name="Signs in", on_alerts=["cpu"])
    raised.runbook(ping(), name="Pings", on_alerts=["cpu"])
    alert_id = await alert(raised.host)
    await settle()
    runs = {r["runbook_name"]: r for r in await runs_of(alert_id)}
    assert runs["Signs in"]["finding_text"] == f"Not run: {alert_commands.NO_SERVICE_CREDENTIAL}"
    assert runs["Pings"]["status"] == "finished" and devices.sent == []


async def test_a_path_runbook_needs_an_alert_of_a_path_test(raised):
    raised.runbook({"kind": "path", "label": "Path", "params": {}}, on_alerts=["cpu"])
    (run,) = await runs_of(await alert(raised.host))
    assert run["finding_text"] == diagnosis.NO_ALERT_PATH_TEST


async def test_shutdown_starts_none_of_the_waiting_runs(raised, devices, monkeypatch):  # noqa: F811
    monkeypatch.setattr(diagnosis, "_raised_gate", asyncio.Semaphore(0))
    raised.runbook(check(), on_alerts=["cpu"])
    alert_id = await alert(raised.host)
    await diagnosis.stop()
    (run,) = await runs_of(alert_id)
    assert (run["status"], run["finding_text"]) == ("skipped", diagnosis.STOPPING)
    assert devices.sent == []


def test_a_save_that_names_no_list_keeps_the_stored_one(lab):  # noqa: F811
    runbook_id = lab.runbook(check(), on_alerts=[" cpu ", "CPU", ""])
    url = f"/api/diagnosis/runbooks/{runbook_id}"
    stored = lab.admin.get(url).json()
    assert [n.lower() for n in stored["on_alerts"]] == ["cpu"]
    body = {key: stored[key] for key in ("name", "device_types", "findings", "default_finding")}
    body["steps"] = [{k: v for k, v in step.items() if k != "position"} for step in stored["steps"]]
    assert made(lab.admin.put(url, json=body), 200)["on_alerts"] == stored["on_alerts"]
    assert made(lab.admin.put(url, json={**body, "on_alerts": []}), 200)["on_alerts"] == []


async def test_a_built_in_runbook_is_given_alerts_and_runs_on_one(raised):
    await db.seed_built_in_diagnosis_runbooks(built_in_runbooks())
    books = raised.admin.get("/api/diagnosis/runbooks").json()["runbooks"]
    before = next(b for b in books if b["name"] == "High CPU")
    url = f"/api/diagnosis/runbooks/{before['id']}/on-alerts"

    saved = made(raised.admin.put(url, json={"on_alerts": [" CPU "], "version": before["version"]}), 200)
    assert saved["on_alerts"] and saved["built_in"] is True
    assert (saved["steps"], saved["version"]) == (before["steps"], before["version"] + 1)
    assert raised.admin.put(url, json={"on_alerts": [], "version": before["version"]}).status_code == 409

    # The next start-up, and a release that changes the runbook, keep the names.
    assert await db.seed_built_in_diagnosis_runbooks(built_in_runbooks()) == 0
    newer = [{**r, "description": "Changed."} if r["name"] == "High CPU" else r for r in built_in_runbooks()]
    assert await db.seed_built_in_diagnosis_runbooks(newer) == 1
    after = await db.get_diagnosis_runbook(before["id"])
    assert (after["description"], after["on_alerts"]) == ("Changed.", saved["on_alerts"])

    alert_id = await alert(raised.host)
    await settle()
    (run,) = await runs_of(alert_id)
    assert (run["runbook_id"], run["started_by"]) == (before["id"], "")
    assert run["status"] == "finished"

