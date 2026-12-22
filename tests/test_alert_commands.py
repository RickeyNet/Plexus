"""An alert's show commands: which ones per catalog entry and platform, run
from the alert page or when the alert is raised, kept with the alert. SSH is
a fake reader; every name and address is invented."""

from __future__ import annotations

import asyncio
import time

import netcontrol.routes.alert_commands as routes
import netcontrol.routes.command_runs as runs
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import alert_commands, alert_guidance
from netcontrol.drivers import get_driver, registered_device_types
from netcontrol.drivers.show_commands import TOPICS

from mcp_helpers import admin_client, user_client
from pg_raw import execute as pg_execute, fetchval as pg_fetchval

DRIVERS = [t for t in registered_device_types() if get_driver(t).show_commands.allowed]


# ── The catalog ──────────────────────────────────────────────────────────────


def test_every_catalog_entry_has_commands_or_says_it_has_none():
    entries = set(alert_guidance.catalog())
    named = set(alert_commands.ENTRY_TOPICS)
    assert entries - named - alert_commands.NO_COMMANDS == set(), "add it to ENTRY_TOPICS or NO_COMMANDS"
    assert (named | alert_commands.NO_COMMANDS) - entries == set()
    assert not named & alert_commands.NO_COMMANDS
    for key, topics in alert_commands.ENTRY_TOPICS.items():
        assert topics and set(topics) <= set(TOPICS), key


@pytest.mark.parametrize("device_type", DRIVERS)
def test_every_topic_command_is_on_the_allow_list(device_type):
    allowed = get_driver(device_type).show_commands
    assert {"system", "cpu", "memory", "interface", "interfaces", "routes"} <= set(allowed.topics) <= set(TOPICS)
    for topic, templates in allowed.topics.items():
        for template in templates:
            for interface in ("Ethernet1/1", None):
                command = alert_commands._fill(template, interface)
                assert command is None or ("{" not in command and allowed.allows(command)), (topic, template)


def test_commands_follow_the_alert_and_the_platform():
    cpu = {"host_id": 7, "alert_type": "threshold", "metric": "cpu", "dedup_key": "7:cpu"}
    assert alert_commands.commands_for(cpu, "cisco_xe") == [
        "show processes cpu sorted",
        "show ip interface brief",
        "show logging",
    ]
    assert alert_commands.commands_for(cpu, "juniper_junos")[0] == "show chassis routing-engine"
    assert alert_commands.commands_for(cpu, "apc_ups") == []
    assert alert_commands.commands_for({**cpu, "metric": "host_down", "alert_type": "status"}, "cisco_xe") == []


def test_the_interface_of_the_alert_is_put_in():
    down = {"host_id": 7, "alert_type": "status", "metric": "interface_critical_down"}
    named = {**down, "dedup_key": "7:interface_critical_down:GigabitEthernet1/0/1"}
    assert alert_commands.commands_for(named, "cisco_xe")[0] == "show interfaces GigabitEthernet1/0/1"
    assert "show interfaces" not in alert_commands.commands_for({**down, "dedup_key": ""}, "cisco_xe")
    # A name that is not a plain word is never sent.
    hostile = {**down, "dedup_key": "7:interface_critical_down:Gi1 | redirect flash:x"}
    assert not any("Gi1" in command for command in alert_commands.commands_for(hostile, "cisco_xe"))

    flap = {"host_id": 7, "alert_type": "syslog", "metric": "syslog_link_flap"}
    assert alert_commands.alert_interface({**flap, "dedup_key": "syslog:link_flap:7:Gi1/0/2"}) == "Gi1/0/2"
    assert alert_commands.alert_interface({**flap, "dedup_key": "syslog:link_flap:8:Gi1/0/2"}) is None
    assert alert_commands.alert_interface({**flap, "dedup_key": "syslog:mac_flap:7:0000.5e00.5301"}) is None
    assert alert_commands.alert_interface({**flap, "dedup_key": "trap:link_flap:7:ifIndex 4"}) is None


# ── From the alert page ──────────────────────────────────────────────────────


class FakeDevices:
    def __init__(self):
        self.sent: list[tuple[str, tuple[str, ...]]] = []
        self.answer = "answer of {}"

    def __call__(self, host, credential, commands, **options):
        self.sent.append((host["ip_address"], commands))
        return {command: (self.answer.format(command), "") for command in commands}


@pytest.fixture
def devices(monkeypatch):
    fake = FakeDevices()
    monkeypatch.setattr(runs, "_read_show_commands", fake)
    return fake


@pytest.fixture
def admin(monkeypatch, request, devices):
    return admin_client(monkeypatch, request)


def _host(admin, group: str, address: str, device_type: str = "cisco_xe") -> tuple[int, int]:
    group_id = int(admin.post("/api/inventory", json={"name": group}).json()["id"])
    body = {"hostname": f"sw-{group}", "ip_address": address, "device_type": device_type}
    added = admin.post(f"/api/inventory/{group_id}/hosts", json=body)
    assert added.status_code == 201, added.text
    return group_id, int(added.json()["id"])


def _credential(client, name: str) -> int:
    made = client.post("/api/credentials", json={"name": name, "username": "reader", "password": "invented-pass-1"})
    assert made.status_code == 201, made.text
    return int(made.json()["id"])


def _alert(host_id: int | None, metric: str = "cpu", **fields) -> int:
    return asyncio.run(
        db.create_monitoring_alert(host_id, None, "threshold", metric, "CPU 95%", severity="critical", **fields)
    )


def _api(alert_id: int) -> str:
    return f"/api/monitoring/alerts/{alert_id}/commands"


def _finished(client, alert_id: int) -> dict:
    for _ in range(100):
        run = client.get(_api(alert_id)).json()["runs"][0]
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.05)
    raise AssertionError("the run did not finish")


def test_run_from_the_alert_and_keep_the_output_with_it(admin, devices):
    _, host_id = _host(admin, "site-a", "192.0.2.11")
    alert_id = _alert(host_id)
    before = admin.get(_api(alert_id)).json()
    assert before["commands"][0] == "show processes cpu sorted" and before["runs"] == [] and before["reason"] == ""
    assert admin.post(_api(alert_id)).status_code == 400  # no credential yet

    started = admin.post(_api(alert_id), json={"credential_id": _credential(admin, "lab")})
    assert started.status_code == 202, started.text
    run = _finished(admin, alert_id)
    assert (run["id"], run["status"], run["created_by"]) == (started.json()["id"], "success", "admin")
    assert devices.sent == [("192.0.2.11", tuple(before["commands"]))]
    output = admin.get(f"/api/command-runs/{run['id']}/hosts/{run['run_host_id']}").json()
    assert output["outputs"][0]["output"] == "answer of show processes cpu sorted"

    # Listed with its alert, not among the command runner's runs.
    assert admin.get("/api/command-runs").json() == []
    # It outlives the job history and goes with the alert.
    asyncio.run(pg_execute("UPDATE command_runs SET created_at = '2026-01-01 00:00:00'"))
    assert asyncio.run(db.delete_expired_command_runs(30)) == 0
    asyncio.run(pg_execute("DELETE FROM monitoring_alerts WHERE id = $1", alert_id))
    assert asyncio.run(pg_fetchval("SELECT COUNT(*) FROM command_run_outputs")) == 0


def test_alerts_with_nothing_to_run(admin, devices):
    _, ups = _host(admin, "power", "192.0.2.21", "apc_ups")
    credential = {"credential_id": _credential(admin, "lab")}
    on_ups = _alert(ups)
    no_device = _alert(None, subject_kind="probe", subject_ref="1", subject_name="web")
    for alert_id, reason in ((on_ups, routes.NO_COMMAND), (no_device, routes.NO_DEVICE)):
        body = admin.get(_api(alert_id)).json()
        assert (body["commands"], body["reason"]) == ([], reason)
        refused = admin.post(_api(alert_id), json=credential)
        assert refused.status_code == 400 and refused.json()["error"]["message"] == reason
    assert admin.get(_api(987654)).status_code == 404
    assert admin.post(_api(987654), json=credential).status_code == 404
    assert devices.sent == []


def test_one_run_of_an_alert_at_a_time(admin, devices):
    _, host_id = _host(admin, "site-a", "192.0.2.31")
    alert_id = _alert(host_id)
    host = asyncio.run(db.get_host(host_id))
    asyncio.run(routes._store(alert_id, host, ["show version"], "admin"))
    answer = admin.post(_api(alert_id), json={"credential_id": _credential(admin, "lab")})
    assert answer.status_code == 409 and devices.sent == []


def test_who_may_run_and_read(admin, devices):
    mine, my_host = _host(admin, "site-a", "192.0.2.41")
    _, other_host = _host(admin, "site-b", "192.0.2.42")
    my_alert, other_alert = _alert(my_host), _alert(other_host)
    other_run, _ = asyncio.run(
        routes._store(other_alert, asyncio.run(db.get_host(other_host)), ["show version"], "admin")
    )
    read = ["monitoring", "jobs"]
    write = [*read, "jobs.write", "credentials", "credentials.write"]

    for name, features in (("no-jobs", ["monitoring"]), ("no-monitoring", ["jobs", "jobs.write"])):
        outsider = user_client(admin, name, features=features)
        assert outsider.get(_api(my_alert)).status_code == 403
        assert outsider.post(_api(my_alert)).status_code == 403
    viewer = user_client(admin, "viewer", features=read, read_groups=[mine])
    assert viewer.get(_api(my_alert)).status_code == 200
    assert viewer.post(_api(my_alert)).status_code == 403

    reader = user_client(admin, "reader", features=write, read_groups=[mine])
    login = {"credential_id": _credential(reader, "reader login")}
    assert reader.post(_api(my_alert), json=login).status_code == 403

    operator = user_client(admin, "operator", features=write, write_groups=[mine])
    own = {"credential_id": _credential(operator, "operator login")}
    unknown = operator.get(_api(987654))
    hidden = operator.get(_api(other_alert))
    assert hidden.status_code == 404 and hidden.json() == unknown.json()
    assert operator.post(_api(other_alert), json=own).status_code == 404
    # Another user's credential is not theirs to use.
    assert operator.post(_api(my_alert), json=login).status_code == 403
    assert devices.sent == []
    assert [r["id"] for r in admin.get(_api(other_alert)).json()["runs"]] == [other_run]
    assert operator.post(_api(my_alert), json=own).status_code == 202
    assert admin.get(_api(my_alert)).json()["runs"][0]["created_by"] == "operator"


# ── When the alert is raised ─────────────────────────────────────────────────


@pytest.fixture
def raised(monkeypatch, devices):
    """The hook in place and the setting on, with fresh limits."""
    monkeypatch.setattr(db_monitoring, "_alert_raised_hook", routes.on_alert_raised)
    monkeypatch.setattr(routes, "_raised_gate", asyncio.Semaphore(routes.RAISED_AT_ONCE))
    monkeypatch.setattr(routes, "_raised_starts", {})
    monkeypatch.setitem(state.MONITORING_CONFIG, "alert_commands_on_raise", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "alert_commands_min_severity", "warning")
    return devices


async def _raise(host_id: int, metric: str = "cpu", severity: str = "critical", key: str = "", **fields) -> int:
    alert_id = await db.create_monitoring_alert(
        host_id, None, "threshold", metric, "high", severity=severity, dedup_key=key, **fields
    )
    await asyncio.gather(*routes._raised_tasks)
    return alert_id


async def _stored_host(address: str, *, confirmed: bool = True) -> int:
    await db.init_db()
    host_id = await db.add_host(await db.create_group(f"g-{address}", ""), f"sw-{address}", address, "cisco_xe")
    await pg_execute("UPDATE hosts SET address_confirmed = $1 WHERE id = $2", int(confirmed), host_id)
    return host_id


@pytest.fixture
def service_login(monkeypatch):
    from routes.crypto import encrypt

    async def _login():
        return {"id": 1, "username": "svc", "password": encrypt("invented-pass-1"), "secret": "", "is_service": 1}

    monkeypatch.setattr(routes, "unattended_credential", _login)


async def test_a_new_alert_runs_its_commands(raised, service_login):
    host_id = await _stored_host("192.0.2.51")
    # An alert that sends no notice collects its evidence too.
    alert_id = await _raise(host_id, notify=False)
    (run,) = await db.list_alert_command_runs(alert_id)
    assert (run["status"], run["created_by"]) == ("success", "")
    assert raised.sent == [("192.0.2.51", tuple(run["commands"]))]
    # The same alert again is not a new one.
    assert await _raise(host_id) == alert_id
    assert len(await db.list_alert_command_runs(alert_id)) == 1


async def test_the_settings_decide(raised, service_login, monkeypatch):
    host_id = await _stored_host("192.0.2.52")
    assert await db.list_alert_command_runs(await _raise(host_id, severity="info", key="a")) == []
    assert await db.list_alert_command_runs(await _raise(host_id, metric="host_down", key="b")) == []
    monkeypatch.setitem(state.MONITORING_CONFIG, "alert_commands_on_raise", False)
    assert await db.list_alert_command_runs(await _raise(host_id, key="c")) == []
    assert raised.sent == []


async def test_a_run_that_could_not_sign_in_says_why(raised, monkeypatch):
    async def _none():
        return None

    monkeypatch.setattr(routes, "unattended_credential", _none)
    host_id = await _stored_host("192.0.2.53")
    (run,) = await db.list_alert_command_runs(await _raise(host_id))
    assert (run["status"], run["error"]) == ("skipped", routes.NO_SERVICE_CREDENTIAL)
    assert raised.sent == []


async def test_the_shared_credential_goes_to_confirmed_addresses_only(raised, service_login):
    host_id = await _stored_host("192.0.2.54", confirmed=False)
    (run,) = await db.list_alert_command_runs(await _raise(host_id))
    assert run["status"] == "skipped" and "awaiting admin confirmation" in run["error"]
    assert raised.sent == []


async def test_a_burst_of_alerts_is_limited(raised, service_login, monkeypatch):
    one, two = await _stored_host("192.0.2.55"), await _stored_host("192.0.2.56")
    for n in range(routes.RAISED_PER_HOST + 2):
        await _raise(one, key=f"k{n}")
    assert len(raised.sent) == routes.RAISED_PER_HOST
    await _raise(two, key="other")
    assert raised.sent[-1][0] == "192.0.2.56"
    # Its window over, the first device may run again.
    later = time.monotonic() + routes.RAISED_WINDOW_SECONDS
    assert routes._within_limits(one, later) and two not in routes._raised_starts
    monkeypatch.setattr(routes, "RAISED_WAITING", 0)
    assert not routes._within_limits(two, later)


async def test_a_failing_hook_never_stops_an_alert(monkeypatch):
    async def _boom(_alert):
        raise RuntimeError("no")

    host_id = await _stored_host("192.0.2.57")
    monkeypatch.setattr(db_monitoring, "_alert_raised_hook", _boom)
    assert await db.create_monitoring_alert(host_id, None, "threshold", "cpu", "high") > 0


def test_the_settings_are_cleaned():
    clean = state._sanitize_monitoring_config
    assert clean({})["alert_commands_on_raise"] is False and clean({})["alert_commands_min_severity"] == "critical"
    kept = clean({"alert_commands_on_raise": True, "alert_commands_min_severity": "Warning"})
    assert (kept["alert_commands_on_raise"], kept["alert_commands_min_severity"]) == (True, "warning")
    assert clean({"alert_commands_min_severity": "nonsense"})["alert_commands_min_severity"] == "critical"
