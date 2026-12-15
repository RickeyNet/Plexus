"""Checks of running state: what is read and compared per platform, the runs
on a schedule and on an alert, the alerts and the device header, and who may
do what. SSH is a fake reader; every name and address is invented."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta

import netcontrol.app as app_module
import netcontrol.routes.running_checks as routes
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import host_health, running_checks as rc

from mcp_helpers import admin_client, user_client
from pg_raw import execute as pg_execute
from test_device_state import IOS

API = "/api/monitoring/running-checks"

STANDBY = """                     P indicates configured to preempt.
Interface   Grp  Pri P State   Active          Standby         Virtual IP
Vl10        10   110 P Active  local           192.0.2.3       192.0.2.1
Vl20        20   100 P Standby 192.0.2.131     local           192.0.2.129
"""
OUTPUTS = {**IOS, "show standby brief": STANDBY, "show vrrp brief": "% Invalid input detected at '^' marker."}


def _check(read: str, params: dict | None = None, operator: str = ">=", expected: float = 1, **fields) -> dict:
    return {
        "name": "Invented check",
        "description": "",
        "enabled": True,
        "host_id": None,
        "group_id": None,
        "read": read,
        "params": rc.clean_params(read, params),
        "operator": operator,
        "expected": expected,
        "severity": "critical",
        "interval_seconds": 900,
        "on_alerts": [],
        **fields,
    }


def _measure(read: str, params: dict | None = None, device_type: str = "cisco_xe", outputs=OUTPUTS) -> rc.Reading:
    check = _check(read, params)
    answers = {c: (outputs.get(c, "% Invalid input detected"), "") for c in rc.commands_for(check, device_type)}
    answers |= {c: (outputs.get(c, ""), "") for c in rc.more_commands(check, device_type, answers)}
    return rc.measure(check, device_type, answers)


# ── What is read ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("read", "params", "value"),
    [
        ("neighbors", {"protocol": "bgp"}, 2),
        ("neighbors", {"protocol": "ospf"}, 2),
        ("neighbors", {}, 6),
        ("gateway", {}, 1),
        ("gateway", {"virtual_ip": "192.0.2.1"}, 1),
        ("gateway", {"virtual_ip": "192.0.2.129"}, 0),
        ("gateway", {"virtual_ip": "203.0.113.1"}, 0),
        ("route", {"prefix": "default"}, 1),
        ("route", {"prefix": "198.51.100.0/24", "next_hop": "192.0.2.9"}, 1),
        ("route", {"prefix": "198.51.100.0/24", "next_hop": "192.0.2.8"}, 0),
        ("route", {"prefix": "203.0.113.0/24"}, 0),
        ("route", {"prefix": "203.0.113.0/24", "vrf": "BLUE"}, 1),
        ("command", {"command": "show  ip ospf neighbor", "pattern": "full/"}, 1),
        ("command", {"command": "show ip ospf neighbor", "pattern": r"^198\.51\.100\.\d+\s", "regex": True}, 3),
    ],
)
def test_the_value_of_each_reading(read, params, value):
    assert _measure(read, params) == rc.Reading(value)


def test_the_gateway_tables_of_other_platforms():
    junos = """Interface     State       Group   VR state VR Mode    Type   Address
irb.10        up             10   master   Active      lcl    192.0.2.2
                                                       vip    192.0.2.1
irb.20        up             20   backup   Active      lcl    192.0.2.130
                                                       vip    192.0.2.129
"""
    assert rc.gateway_groups(junos) == [("192.0.2.1", True), ("192.0.2.129", False)]
    nxos = "Vlan10      10  110 P Active   local            192.0.2.3        192.0.2.1       (conf)"
    assert rc.gateway_groups(nxos) == [("192.0.2.1", True)]


def test_what_was_not_read_has_no_value():
    check = _check("command", {"command": "show version", "pattern": "x"})
    for answer, says in (
        (("", "ReadTimeout"), "did not finish"),
        (("% Invalid input detected at '^' marker.", ""), "does not accept"),
    ):
        reading = rc.measure(check, "cisco_xe", {"show version": answer})
        assert reading.value is None and says in reading.error
        assert rc.verdict(check, reading) == rc.UNREAD
    assert _measure("route", {"prefix": "2001:db8::/32"}).value is None
    assert _measure("gateway", outputs={}).value is None
    odd = {"show standby brief": "Vlan10 - Group 10\n  Virtual IP address is 192.0.2.1\n"}
    assert "known format" in _measure("gateway", outputs=odd).error
    # A table too large to print is not asked for.
    size = "Total           90000        90000        0   1\n"
    default = _check("route", {"prefix": "default"})
    assert rc.more_commands(default, "cisco_xe", {"show ip route summary": (size, "")}) == ()
    large = _measure("route", {"prefix": "default"}, outputs={**OUTPUTS, "show ip route summary": size})
    assert large.value is None and "more than" in large.error


def test_a_check_only_applies_where_its_commands_are_allowed():
    standby = _check("command", {"command": "show standby brief", "pattern": "Active"})
    assert rc.applies(standby, "cisco_xe") and not rc.applies(standby, "juniper_junos")
    assert not rc.applies(_check("gateway"), "fortinet") and not rc.applies(_check("neighbors"), "apc_ups")
    assert rc.applies(_check("metric", {"metric": "cpu_percent"}), "apc_ups")
    # Only the protocol named is asked for; a platform that does not read it
    # is left out, not counted as having none.
    eigrp = _check("neighbors", {"protocol": "eigrp"})
    assert rc.commands_for(eigrp, "cisco_xe") == ("show ip eigrp neighbors",)
    assert not rc.applies(eigrp, "juniper_junos") and rc.applies(_check("neighbors"), "juniper_junos")


@pytest.mark.parametrize(
    ("read", "params"),
    [
        ("command", {"command": "show run | include x", "pattern": "x"}),
        ("command", {"command": "show version", "pattern": "("} | {"regex": True}),
        ("command", {"command": "show version", "pattern": " "}),
        ("route", {"prefix": "not a prefix"}),
        ("route", {"prefix": "default", "next_hop": "gi0/1"}),
        ("gateway", {"virtual_ip": "x"}),
        ("neighbors", {"protocol": "rip"}),
        ("neighbors", {"extra": 1}),
        ("other", {}),
    ],
)
def test_what_a_check_cannot_read_is_refused(read, params):
    with pytest.raises(ValueError):
        rc.clean_params(read, params)


def test_what_it_says():
    peers = _check("neighbors", {"protocol": "bgp"}, ">=", 2)
    assert rc.describe(peers, rc.Reading(1)) == "1 BGP neighbor up, expected at least 2"
    route = _check("route", {"prefix": "default", "next_hop": "192.0.2.1"}, "==", 1)
    assert rc.describe(route, rc.Reading(0)) == "Route 0.0.0.0/0 via 192.0.2.1 is not in the route table"
    assert rc.verdict(route, rc.Reading(0)) == rc.FAIL and rc.verdict(route, rc.Reading(1)) == rc.PASS


# ── Runs ─────────────────────────────────────────────────────────────────────


class FakeDevices:
    def __init__(self):
        self.sent: list[tuple[str, list[str]]] = []
        self.outputs = dict(OUTPUTS)
        self.fails: Exception | None = None

    def __call__(self, host, credential, commands, *, then=None, **options):
        if self.fails:
            raise self.fails
        answers = {c: (self.outputs.get(c, "% Invalid input detected"), "") for c in commands}
        answers |= {c: (self.outputs.get(c, ""), "") for c in (then(answers) if then else ())}
        self.sent.append((host["ip_address"], list(answers)))
        return answers


@pytest.fixture
def devices(monkeypatch):
    fake = FakeDevices()

    async def _login():
        from routes.crypto import encrypt

        return {"id": 1, "username": "svc", "password": encrypt("invented-pass-1"), "secret": "", "is_service": 1}

    monkeypatch.setattr(routes, "_read_show_commands", fake)
    monkeypatch.setattr(routes, "unattended_credential", _login)
    monkeypatch.setattr(routes, "_gate", asyncio.Semaphore(routes.HOST_CONCURRENCY))
    monkeypatch.setattr(routes, "_alert_starts", {})
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    return fake


async def _host(address: str, *, confirmed: bool = True, device_type: str = "cisco_xe") -> int:
    await db.init_db()
    host_id = await db.add_host(await db.create_group(f"g-{address}", ""), f"sw-{address}", address, device_type)
    await pg_execute("UPDATE hosts SET address_confirmed = $1 WHERE id = $2", int(confirmed), host_id)
    return host_id


async def _stored(check: dict) -> dict:
    stored = await db.get_running_check(await db.create_running_check(check, "admin"))
    assert stored is not None
    return stored


async def _result(check: dict) -> dict:
    (row,) = await db.list_running_check_results(check["id"])
    return row


async def _open(host_id: int) -> list[dict]:
    rows = await db.get_monitoring_alerts(host_id=host_id)
    return [a for a in rows if a["alert_type"] == rc.ALERT_TYPE and not a["acknowledged"]]


async def test_a_scheduled_failure_alerts_shows_on_the_header_and_resolves(devices):
    host_id = await _host("192.0.2.61")
    check = await _stored(_check("neighbors", {"protocol": "bgp"}, ">=", 2, host_id=host_id))
    route = await _stored(_check("route", {"prefix": "default"}, "==", 1, host_id=host_id))
    task = await routes.run_due_checks()
    assert task is not None
    await task
    # One session for both checks, and nothing due again before the interval.
    assert len(devices.sent) == 1
    assert await routes.run_due_checks() is None
    assert {(await _result(c))["status"] for c in (check, route)} == {"pass"} and await _open(host_id) == []

    devices.outputs["show bgp all summary"] = ""
    await routes.run_checks([check], "schedule")
    first = await _result(check)
    assert (first["status"], first["value"], first["detail"]) == ("fail", 0, "0 BGP neighbors up, expected at least 2")
    await routes.run_checks([check], "schedule")
    again = await _result(check)
    assert again["status_since"] == first["status_since"] and again["checked_at"] > first["checked_at"]
    (alert,) = await _open(host_id)
    assert alert["message"] == "Invented check: 0 BGP neighbors up, expected at least 2"
    assert (alert["severity"], alert["metric"]) == ("critical", f"running_check_{check['id']}")

    health = await host_health.host_health(await db.get_host(host_id), {}, None)
    (reason,) = health["reasons"]
    assert health["state"] == "critical" and reason["message"] == alert["message"]
    assert reason["subject"] == {"type": "running_check", "id": check["id"], "name": ""}
    assert reason["guidance"]["key"] == "type:running_check"

    # Not read: the alert stays. Read and right: it resolves.
    devices.fails = TimeoutError()
    await routes.run_checks([check], "schedule")
    assert (await _result(check))["status"] == "unread" and len(await _open(host_id)) == 1
    devices.fails = None
    devices.outputs = dict(OUTPUTS)
    await routes.run_checks([check], "schedule")
    assert await _open(host_id) == []


async def test_an_alert_starts_the_checks_that_name_it(devices, monkeypatch):
    monkeypatch.setattr(db_monitoring, "_alert_raised_hook", app_module._on_alert_raised)
    host_id, other_id = await _host("192.0.2.62"), await _host("192.0.2.63")
    check = await _stored(
        _check("gateway", {"virtual_ip": "192.0.2.129"}, "==", 1, interval_seconds=0, on_alerts=["Host_Flap"])
    )
    await _stored(_check("gateway", {}, interval_seconds=0, on_alerts=["something else"]))

    async def _raise(metric: str, on: int, key: str) -> None:
        await db.create_monitoring_alert(on, None, "status", metric, "invented", dedup_key=key)
        await asyncio.gather(*routes._alert_tasks)

    # Never on a schedule, and not for another alert.
    assert await routes.run_due_checks() is None
    await _raise("cpu", host_id, "a")
    assert devices.sent == []
    await _raise("host_flap", host_id, "b")
    assert [address for address, _ in devices.sent] == ["192.0.2.62"]
    found = await _result(check)
    assert (found["host_id"], found["status"], found["run_on"]) == (host_id, "fail", "alert")
    assert len(await _open(host_id)) == 1
    # The same alert flapping does not start it again at once; another device's does.
    await _raise("host_flap", host_id, "c")
    await _raise("host_flap", other_id, "d")
    assert [address for address, _ in devices.sent] == ["192.0.2.62", "192.0.2.63"]
    assert routes._may_start(check["id"], host_id, time.monotonic() + routes.ALERT_GAP_SECONDS)


async def test_a_check_can_name_the_alert_rule(devices, monkeypatch):
    monkeypatch.setattr(db_monitoring, "_alert_raised_hook", routes.on_alert_raised)
    host_id = await _host("192.0.2.64")
    rule_id = await db.create_alert_rule(name="Core CPU high", metric="cpu", value=90)
    await _stored(_check("gateway", {}, interval_seconds=0, on_alerts=["core cpu high"]))
    await db.create_monitoring_alert(host_id, None, "threshold", "cpu", "high", rule_id=rule_id, dedup_key="r")
    await asyncio.gather(*routes._alert_tasks)
    assert len(devices.sent) == 1


async def test_a_polled_value_is_compared_without_signing_in(devices):
    host_id = await _host("192.0.2.65", confirmed=False)
    cpu = await _stored(_check("metric", {"metric": "cpu_percent"}, "<", 80, host_id=host_id))
    tunnels = await _stored(_check("metric", {"metric": "vpn_tunnels_up"}, ">=", 2, host_id=host_id))
    now = datetime.now(UTC)

    async def _sample(at: datetime, **values) -> None:
        rows = [(host_id, name, "{}", float(value)) for name, value in values.items()]
        await db.create_metric_samples_batch(rows, sampled_at=at.strftime("%Y-%m-%d %H:%M:%S"))

    # Too old to be the state now.
    await _sample(now - timedelta(hours=40), cpu_percent=95)
    await routes.run_checks([cpu], "schedule")
    assert (await _result(cpu))["status"] == "unread"
    # A poll stores 0 tunnels when it read none: not a failure.
    await _sample(now - timedelta(seconds=30), cpu_percent=91.5, vpn_tunnels_up=0, vpn_tunnels_down=0)
    await routes.run_checks([cpu, tunnels], "schedule")
    failed = await _result(cpu)
    assert (failed["status"], failed["detail"]) == ("fail", "cpu_percent is 91.5, expected less than 80")
    assert (await _result(tunnels))["status"] == "unread"
    await _sample(now, vpn_tunnels_up=0, vpn_tunnels_down=2)
    await routes.run_checks([tunnels], "schedule")
    assert (await _result(tunnels))["status"] == "fail"
    assert devices.sent == []


async def test_a_device_plexus_may_not_sign_in_to_is_unread_and_says_why(devices, monkeypatch):
    waiting = await _host("192.0.2.66", confirmed=False)
    ping = await _host("192.0.2.67")
    await db.set_hosts_monitoring_mode([ping], "ping")
    off = await _host("192.0.2.68")
    await db.set_hosts_monitoring_mode([off], "off")
    remote = await _host("192.0.2.69")

    async def _assigned(hosts):
        return {remote: 1}, {}

    monkeypatch.setattr(routes.remote_pollers, "assigned_pollers", _assigned)
    check = await _stored(_check("gateway"))
    await routes.run_checks([check], "schedule")
    rows = {r["host_id"]: r for r in await db.list_running_check_results(check["id"])}
    assert set(rows) >= {waiting, ping, remote} and off not in rows
    assert "awaiting admin confirmation" in rows[waiting]["detail"]
    assert (rows[ping]["detail"], rows[remote]["detail"]) == (routes.NOT_FULL, routes.REMOTE)
    assert not {"192.0.2.66", "192.0.2.67", "192.0.2.69"} & {address for address, _ in devices.sent}

    async def _none():
        return None

    monkeypatch.setattr(routes, "unattended_credential", _none)
    only = await _stored(_check("gateway", host_id=waiting))
    await routes.run_checks([only], "schedule")
    assert (await _result(only))["detail"] == routes.NO_CREDENTIAL


async def test_a_suppressed_device_stores_its_result_and_raises_nothing(devices):
    host_id = await _host("192.0.2.70")
    check = await _stored(_check("neighbors", {"protocol": "bgp"}, ">=", 9, host_id=host_id))
    await pg_execute(
        "INSERT INTO alert_suppressions (host_id, metric, starts_at, ends_at) VALUES ($1, $2, $3, $4)",
        host_id,
        f"running_check_{check['id']}",
        "2020-01-01 00:00:00",
        "2099-01-01 00:00:00",
    )
    await routes.run_checks([check], "schedule")
    assert (await _result(check))["status"] == "fail" and await _open(host_id) == []


async def test_a_device_no_longer_covered_loses_its_result_and_alert(devices):
    host_id = await _host("192.0.2.71")
    group_id = (await db.get_host(host_id))["group_id"]
    check = await _stored(_check("neighbors", {"protocol": "bgp"}, ">=", 9, group_id=group_id))
    await routes.run_checks([check], "schedule")
    assert len(await _open(host_id)) == 1
    await pg_execute("UPDATE hosts SET group_id = $1 WHERE id = $2", await db.create_group("elsewhere", ""), host_id)
    await routes.run_checks([check], "schedule")
    assert await db.list_running_check_results(check["id"]) == [] and await _open(host_id) == []


async def test_a_run_of_the_check_as_it_was_stores_nothing(devices):
    host_id = await _host("192.0.2.72")
    before = await _stored(_check("neighbors", {"protocol": "bgp"}, ">=", 9, host_id=host_id))
    await db.update_running_check(before["id"], {**before, "expected": 2}, reset=True)
    await routes.run_checks([before], "schedule")
    assert await db.list_running_check_results(before["id"]) == [] and await _open(host_id) == []


# ── The API ──────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request, devices):
    return admin_client(monkeypatch, request)


def _api_host(admin, group: str, address: str, device_type: str = "cisco_xe") -> tuple[int, int]:
    group_id = int(admin.post("/api/inventory", json={"name": group}).json()["id"])
    body = {"hostname": f"sw-{group}", "ip_address": address, "device_type": device_type}
    added = admin.post(f"/api/inventory/{group_id}/hosts", json=body)
    assert added.status_code == 201, added.text
    return group_id, int(added.json()["id"])


def _body(**fields) -> dict:
    return {"name": "Peers up", "read": "neighbors", "params": {"protocol": "bgp"}, "expected": 9, **fields}


def test_create_run_change_and_delete(admin):
    _, host_id = _api_host(admin, "checks", "192.0.2.81")
    made = admin.post(API, json=_body(host_id=host_id, on_alerts=[" host_down ", "HOST_DOWN"]))
    assert made.status_code == 201, made.text
    check = made.json()
    assert check["on_alerts"] == ["HOST_DOWN"] and check["params"] == {"protocol": "bgp"}
    path = f"{API}/{check['id']}"
    assert admin.post(f"{path}/run").status_code == 202

    def _results() -> list[dict]:
        for _ in range(100):
            answer = admin.get(f"{path}/results").json()
            if answer["results"] and not answer["check"]["running"]:
                return answer["results"]
            time.sleep(0.05)
        raise AssertionError("the run did not finish")

    (result,) = _results()
    assert (result["status"], result["run_on"], result["value"]) == ("fail", "manual", 2)
    (listed,) = [c for c in admin.get(API).json() if c["id"] == check["id"]]
    assert (listed["failing"], listed["passing"], listed["unread"]) == (1, 0, 0)
    assert listed["hostname"] == "sw-checks" and "revision" not in listed

    # Its schedule alone keeps the results; what it expects drops them and its alert.
    assert admin.put(path, json={"interval_seconds": 600}).json()["interval_seconds"] == 600
    assert len(_results()) == 1 and len(asyncio.run(_open(host_id))) == 1
    assert admin.put(path, json={"expected": 2}).status_code == 200
    assert admin.get(f"{path}/results").json()["results"] == [] and asyncio.run(_open(host_id)) == []
    assert admin.put(path, json={"enabled": False}).status_code == 200
    assert admin.post(f"{path}/run").status_code == 409
    assert admin.delete(path).status_code == 200
    assert admin.get(f"{path}/results").status_code == 404 and admin.delete(path).status_code == 404


def test_what_is_refused(admin):
    _, host_id = _api_host(admin, "refused", "192.0.2.82", "juniper_junos")
    empty = int(admin.post("/api/inventory", json={"name": "empty"}).json()["id"])
    for fields, says in (
        ({"read": "command", "params": {"command": "reload", "pattern": "x"}}, "allow list"),
        ({"read": "command", "params": {"command": "show standby brief", "pattern": "x"}}, "allow list"),
        ({"read": "metric", "params": {"metric": "cpu_percnt"}}, "No poll stores"),
        ({"read": "route", "params": {"prefix": "default"}}, "either true or false"),
        ({"operator": "~"}, "Unknown operator"),
        ({"interval_seconds": 60}, "300 seconds"),
        ({"interval_seconds": 0}, "Set a schedule"),
        ({"severity": "loud"}, "validation"),
        ({"name": "  "}, "name"),
    ):
        answer = admin.post(API, json=_body(host_id=host_id, **fields))
        assert answer.status_code in (400, 422) and says in answer.text, (fields, answer.text)
    assert admin.post(API, json=_body(host_id=987654)).status_code == 400
    # A group with no device yet may have a check waiting for its first.
    waiting = admin.post(API, json=_body(group_id=empty))
    assert waiting.status_code == 201
    assert admin.put(f"{API}/{waiting.json()['id']}", json={"surprise": 1}).status_code == 400


def test_who_may_read_change_and_run(admin, devices):
    mine, my_host = _api_host(admin, "mine", "192.0.2.83")
    theirs, other_host = _api_host(admin, "theirs", "192.0.2.84")
    my_check = admin.post(API, json=_body(host_id=my_host)).json()["id"]
    other_check = admin.post(API, json=_body(group_id=theirs)).json()["id"]
    shared = admin.post(API, json=_body()).json()["id"]
    asyncio.run(pg_execute("UPDATE hosts SET address_confirmed = 1 WHERE id = ANY($1::int[])", [my_host, other_host]))
    asyncio.run(routes.run_checks([asyncio.run(db.get_running_check(shared))], "schedule"))

    read, write = ["monitoring"], ["monitoring", "monitoring.write", "jobs", "jobs.write"]
    assert user_client(admin, "none", features=["jobs"]).get(API).status_code == 403
    viewer = user_client(admin, "viewer", features=read, read_groups=[mine])
    assert viewer.post(API, json=_body(host_id=my_host)).status_code == 403
    assert viewer.post(f"{API}/{my_check}/run").status_code == 403

    operator = user_client(admin, "operator", features=write, write_groups=[mine])
    listed = {c["id"]: c for c in operator.get(API).json()}
    assert set(listed) == {my_check, shared} and listed[shared]["failing"] == 1
    assert [r["host_id"] for r in operator.get(f"{API}/{shared}/results").json()["results"]] == [my_host]
    before = asyncio.run(db.get_running_check(other_check))
    unknown = operator.get(f"{API}/987654/results")
    hidden = operator.get(f"{API}/{other_check}/results")
    assert hidden.status_code == 404 and hidden.json() == unknown.json()
    assert operator.put(f"{API}/{other_check}", json={"name": "taken"}).status_code == 404
    assert operator.delete(f"{API}/{other_check}").status_code == 404
    assert operator.post(f"{API}/{other_check}/run").status_code == 404
    assert asyncio.run(db.get_running_check(other_check)) == before
    # Neither every device nor another group is theirs to check.
    assert operator.put(f"{API}/{shared}", json={"name": "taken"}).status_code == 403
    assert operator.put(f"{API}/{my_check}", json={"host_id": other_host}).status_code == 403
    assert operator.post(API, json=_body()).status_code == 403
    assert operator.post(API, json=_body(group_id=theirs)).status_code == 403
    assert operator.post(API, json=_body(host_id=my_host)).status_code == 201

    # Without Jobs, only checks that sign in to nothing.
    watcher = user_client(admin, "watcher", features=write[:2], write_groups=[mine])
    metric = {"read": "metric", "params": {"metric": "cpu_percent"}, "operator": "<", "expected": 80}
    assert watcher.post(API, json=_body(host_id=my_host)).status_code == 403
    made = watcher.post(API, json=_body(host_id=my_host, **metric))
    assert made.status_code == 201
    live = {"read": "gateway", "params": {}}
    assert watcher.put(f"{API}/{made.json()['id']}", json=live).status_code == 403
    assert watcher.post(f"{API}/{my_check}/run").status_code == 403
