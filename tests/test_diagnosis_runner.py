"""Running a diagnosis runbook on a device: each step stored as it ends, the
branches, the finding, and that every run ends: a device that does not answer,
a refused command, a cancel, a restart, two starts at once. SSH is a fake
reader."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import netcontrol.app as app_module
import netcontrol.routes.command_runs as command_runs
import netcontrol.routes.running_checks as live_checks
import pytest
import routes.database as db
from netcontrol import diagnosis_runner as runner
from netcontrol.diagnosis_runbooks import clean_runbook, follow
from netcontrol.routes.diagnosis import OTHER_PATH_TEST

from mcp_helpers import admin_client, user_client
from pg_raw import execute as pg_execute, fetchval as pg_fetchval

BOOKS, RUNS = "/api/diagnosis/runbooks", "/api/diagnosis/runs"
SW, OTHER = "192.0.2.11", "192.0.2.12"
REJECTED = "  ^\n% Invalid input detected at '^' marker."
SECRETS = "enable password invented-pass-9\nsnmp-server community invented-community RO\nup"


class FakeDevices:
    """Stands in for ``_read_show_commands``. ``hold`` keeps every session
    waiting until ``release`` is set."""

    def __init__(self):
        self.sent: list[tuple[str, ...]] = []
        self.answers: dict[str, tuple[str, str]] = {}
        self.down: Exception | None = None
        self.reached, self.release = threading.Event(), threading.Event()
        self.release.set()

    def hold(self):
        self.release.clear()

    def __call__(self, host, credential, commands, **options):
        assert options["autodetect"] is False
        self.sent.append(commands)
        self.reached.set()
        assert self.release.wait(30)
        if self.down:
            raise self.down
        return {c: self.answers.get(c, (f"answer of {c}", "")) for c in commands}


@pytest.fixture
def devices(monkeypatch):
    fake = FakeDevices()
    monkeypatch.setattr(command_runs, "_read_show_commands", fake)
    monkeypatch.setattr(live_checks, "_read_show_commands", fake)
    monkeypatch.setattr(live_checks, "_gate", asyncio.Semaphore(live_checks.HOST_CONCURRENCY))
    return fake


@pytest.fixture
def pings(monkeypatch):
    """The addresses pinged; ``pings.answer`` is what each gets."""

    class Pings(list):
        answer = {"alive": True, "packets_sent": 3, "packets_received": 3, "error": ""}

    seen = Pings()

    async def ping(address, **_options):
        seen.append(address)
        return seen.answer

    monkeypatch.setattr(runner.icmp, "ping_host", ping)
    return seen


@pytest.fixture
def admin(monkeypatch, request, devices, pings):
    client = admin_client(monkeypatch, request)
    # Before the app stops, which waits for the sessions still held.
    request.addfinalizer(devices.release.set)
    return client


def show(*commands, **extra) -> dict:
    return {"kind": "show", "label": "Show", "params": {"commands": list(commands)}, **extra}


def check(pattern="up", expected=1, **extra) -> dict:
    params = {"command": "show ip interface brief", "pattern": pattern}
    return {
        "kind": "check",
        "label": "Port",
        "params": {"read": "command", "params": params, "operator": ">=", "expected": expected},
        **extra,
    }


def cpu(**extra) -> dict:
    return {
        "kind": "poll",
        "label": "CPU",
        "params": {"metric": "cpu_percent", "operator": "<", "expected": 90},
        **extra,
    }


def ping(target="device", **extra) -> dict:
    return {"kind": "ping", "label": "Ping", "params": {"target": target}, **extra}


PATH = {"kind": "path", "label": "Path"}
FINDINGS = {"port_down": "The port is down.", "unreachable": "The device does not answer.", "fine": "All is well."}


def book(*steps, **extra) -> dict:
    return {"name": "Look", "device_types": ["cisco_xe"], "findings": FINDINGS, "steps": list(steps), **extra}


def made(answer, status=201) -> dict:
    assert answer.status_code == status, answer.text
    return answer.json()


class Lab:
    """A group with one switch, a credential, and what runs a runbook there."""

    def __init__(self, admin):
        self.admin = admin
        self.group = made(admin.post("/api/inventory", json={"name": "lab"}))["id"]
        self.host = self.add_host("sw-1", SW)
        login = {"name": "login", "username": "reader", "password": "invented-pass-1"}
        self.credential = made(admin.post("/api/credentials", json=login))["id"]

    def add_host(self, name, address, group=None, device_type="cisco_xe") -> int:
        body = {"hostname": name, "ip_address": address, "device_type": device_type}
        return made(self.admin.post(f"/api/inventory/{group or self.group}/hosts", json=body))["id"]

    def runbook(self, *steps, **extra) -> int:
        return made(self.admin.post(BOOKS, json=book(*steps, **extra)))["id"]

    def body(self, runbook_id, **extra) -> dict:
        return {"runbook_id": runbook_id, "host_id": self.host, "credential_id": self.credential, **extra}

    def start(self, runbook_id, **extra) -> dict:
        return made(self.admin.post(RUNS, json=self.body(runbook_id, **extra)), 202)

    def ended(self, run_id) -> dict:
        for _ in range(200):
            run = self.admin.get(f"{RUNS}/{run_id}").json()
            if run["status"] != "running":
                return run
            time.sleep(0.05)
        raise AssertionError("the run did not end")

    def run(self, *steps, **extra) -> dict:
        return self.ended(self.start(self.runbook(*steps), **extra)["id"])


@pytest.fixture
def lab(admin):
    return Lab(admin)


def results(run) -> list[str]:
    return [step["result"] for step in run["steps"]]


# ── Steps, branches and findings ─────────────────────────────────────────────


def test_follow_names_a_step_or_a_finding():
    runbook = clean_runbook(
        book(check(on_fail="step:3", on_pass="finish:fine"), cpu(), cpu(on_fail="finish:port_down"))
    )
    assert follow(runbook, 1, "pass") == "fine"
    assert follow(runbook, 1, "fail") == 3
    assert follow(runbook, 1, "not_read") == 2
    assert follow(runbook, 3, "fail") == "port_down"
    assert follow(runbook, 3, "pass") == "inconclusive"


def test_a_failed_check_jumps_over_a_step_and_ends_with_its_finding(lab, devices):
    devices.answers["show ip interface brief"] = ("Gi1/0/1 administratively down", "")
    run = lab.run(check(on_fail="step:3"), cpu(), show("show version", on_pass="finish:port_down"), cpu())
    assert (run["status"], run["finding_code"]) == ("finished", "port_down")
    assert run["finding_text"] == "The port is down. Step 3 (Show): 1 command read."
    assert results(run) == ["fail", "skipped", "pass", "skipped"]
    said = '0 lines match "up" in show ip interface brief, expected at least 1'
    assert run["steps"][0]["summary"] == said
    assert run["finished_at"] and run["started_by"] == "admin" and run["hostname"] == "sw-1"
    assert devices.sent == [("show ip interface brief",), ("show version",)]
    step = run["steps"][2]
    output = lab.admin.get(f"/api/command-runs/{step['command_run_id']}/hosts/{step['command_run_host_id']}").json()
    assert [o["output"] for o in output["outputs"]] == ["answer of show version"]
    assert [r["id"] for r in lab.admin.get(f"{RUNS}?host_id={lab.host}").json()["runs"]] == [run["id"]]


def test_a_step_is_stored_as_it_ends(lab, devices):
    devices.hold()
    started = lab.start(lab.runbook(ping(), show("show version")))
    assert started["status"] == "running" and started["joined"] is False
    assert devices.reached.wait(10)
    halfway = lab.admin.get(f"{RUNS}/{started['id']}").json()
    assert halfway["status"] == "running" and results(halfway) == ["pass", ""]
    assert halfway["steps"][0]["summary"] == "The device answered 3 of 3 pings"
    devices.release.set()
    assert results(lab.ended(started["id"])) == ["pass", "pass"]


def test_an_unreachable_device_ends_with_a_finding(lab, devices, pings):
    devices.down = TimeoutError(f"{SW} did not answer")
    pings.answer = {**pings.answer, "alive": False, "packets_received": 0}
    run = lab.run(ping(), check(), show("show version", on_not_read="finish:unreachable"))
    assert (run["status"], run["finding_code"]) == ("finished", "unreachable")
    assert results(run) == ["fail", "not_read", "not_read"]
    assert [s["summary"] for s in run["steps"]] == [
        "The device answered 0 of 3 pings, expected at least 1",
        "No answer over SSH",
        "No answer over SSH",
    ]
    assert SW not in str(run)


def test_a_command_the_device_refuses_is_not_read(lab, devices):
    devices.answers["show vrf"] = devices.answers["show ip interface brief"] = (REJECTED, "")
    run = lab.run(show("show version", "show vrf"), check())
    assert (run["status"], run["finding_code"]) == ("finished", "inconclusive")
    assert results(run) == ["not_read", "not_read"]
    assert run["steps"][0]["summary"] == "show vrf: The device does not accept this command"
    assert run["steps"][1]["summary"] == "The device does not accept this command"


def test_a_command_not_on_the_devices_allow_list_is_never_sent(lab, devices):
    junos = lab.add_host("rt-1", OTHER, device_type="juniper_junos")
    runbook = lab.runbook(show("show ip route"), check(), device_types=["cisco_xe", "juniper_junos"])
    run = lab.ended(lab.start(runbook, host_id=junos)["id"])
    assert run["status"] == "finished" and results(run) == ["not_read", "not_read"]
    assert run["steps"][0]["summary"] == "No command of this run is for this device type"
    assert run["steps"][1]["summary"] == runner.NO_CHECK
    assert devices.sent == []


def test_a_full_command_run_slot_and_a_broken_step_do_not_stop_the_run(lab, devices, pings, monkeypatch):
    monkeypatch.setattr(command_runs, "MAX_ACTIVE_RUNS", 0)

    async def broken(*_args):
        raise RuntimeError("invented detail")

    monkeypatch.setattr(runner, "_poll", broken)
    pings.answer = {**pings.answer, "alive": False, "error": "invented detail"}
    run = lab.run(show("show version"), cpu(), ping(on_not_read="finish:fine"))
    assert [s["summary"] for s in run["steps"]] == [runner.SLOT_FULL, runner.STEP_BROKE, runner.NO_TOOL]
    assert run["finding_code"] == "fine" and devices.sent == [] and "invented detail" not in str(run)


async def test_a_poll_counts_only_while_it_is_fresh(lab):
    runbook = lab.runbook(cpu())
    assert lab.ended(lab.start(runbook)["id"])["steps"][0]["result"] == "not_read"
    for minutes, value, result in ((600, 5, "not_read"), (0, 95, "fail"), (0, 5, "pass")):
        await pg_execute("DELETE FROM metric_samples")
        await pg_execute(
            "INSERT INTO metric_samples (host_id, metric_name, labels_json, value, sampled_at) "
            f"VALUES ({lab.host}, 'cpu_percent', '{{}}', {value}, now() - interval '{minutes} minutes')"
        )
        assert results(lab.ended(lab.start(runbook)["id"])) == [result]


async def test_secrets_a_device_prints_stay_out_of_the_run_and_are_masked_in_its_output(lab, devices):
    devices.answers["show ip interface brief"] = devices.answers["show version"] = (SECRETS, "")
    run = lab.run(check(), show("show version"))
    assert results(run) == ["pass", "pass"]
    assert "invented-pass-9" not in str(run) and "invented-community" not in str(run)
    viewer = user_client(lab.admin, "viewer", features=["jobs"], read_groups=[lab.group])
    step = viewer.get(f"{RUNS}/{run['id']}").json()["steps"][1]
    shown = viewer.get(f"/api/command-runs/{step['command_run_id']}/hosts/{step['command_run_host_id']}").json()
    assert shown["secrets_masked"] is True
    assert "invented-pass-9" not in str(shown) and "invented-community" not in str(shown)


# ── Path tests ───────────────────────────────────────────────────────────────


def hop(ttl, address=None):
    return {"ttl": ttl, "address": address, "rtt_ms": 1.0 if address else None, "loss_pct": 0.0 if address else 100.0}


async def path_test(name, target="198.51.100.9") -> int:
    return await db.create_path_test(
        {
            "name": name,
            "target": target,
            "protocol": "icmp",
            "max_hops": 9,
            "interval_seconds": 300,
            "enabled": True,
            "failures_to_alert": 3,
        }
    )


async def path_run(test_id, status, hops, minutes=0) -> int:
    return await db.record_path_test_run(
        test_id,
        started_at=datetime.now(UTC) - timedelta(minutes=minutes),
        status=status,
        hops=hops,
        hop_count=len(hops),
        rtt_ms=None,
        changed=False,
        path_hash="",
        error="invented detail" if status == "error" else "",
        state=None,
    )


async def test_a_path_step_reads_the_newest_run_and_pings_the_silent_hop(lab, pings):
    test_id = await path_test("to app")
    runbook = lab.runbook(PATH, ping("silent_hop"))
    assert lab.admin.post(RUNS, json=lab.body(runbook)).status_code == 400
    assert lab.admin.post(RUNS, json=lab.body(runbook, path_test_id=987654)).status_code == 404
    assert lab.admin.post(RUNS, json=lab.body(lab.runbook(cpu()), path_test_id=test_id)).status_code == 400

    def diagnose() -> dict:
        return lab.ended(lab.start(runbook, path_test_id=test_id)["id"])

    assert [s["summary"] for s in diagnose()["steps"]] == [runner.NO_PATH_RUN, runner.NO_SILENT_HOP]

    await path_run(test_id, "reached", [hop(1, "198.51.100.1"), hop(2, "198.51.100.2")], minutes=40)
    stale = diagnose()
    assert stale["steps"][0]["summary"] == runner.NO_PATH_RUN and pings == []

    broken = await path_run(test_id, "unreached", [hop(1, "198.51.100.1"), hop(2), hop(3)], minutes=5)
    run = diagnose()
    assert results(run) == ["fail", "pass"] and pings == ["198.51.100.2"]
    assert run["steps"][0]["path_run_id"] == broken and run["path_test_id"] == test_id
    assert run["steps"][1]["summary"] == "Hop 2 answered 3 of 3 pings"
    assert "198.51.100" not in str(run)

    await path_run(test_id, "unreached", [hop(1, "198.51.100.1"), hop(2, "198.51.100.2"), hop(3)], minutes=4)
    assert diagnose()["steps"][1]["summary"] == runner.UNKNOWN_HOP
    await path_run(test_id, "error", [], minutes=3)
    failed = diagnose()
    assert failed["steps"][0]["summary"] == runner.PATH_ERROR and "invented detail" not in str(failed)
    await path_run(test_id, "reached", [hop(1, "198.51.100.1")], minutes=2)
    assert results(diagnose()) == ["pass", "not_read"]


# ── Two people, cancelling, changing the runbook ─────────────────────────────


def test_two_starts_at_once_share_one_run(lab, devices):
    devices.hold()
    runbook = lab.runbook(show("show version"))
    with ThreadPoolExecutor(6) as pool:
        starts = list(pool.map(lambda _n: lab.start(runbook), range(6)))
    assert len({s["id"] for s in starts}) == 1
    assert sorted(s["joined"] for s in starts) == [False] + [True] * 5
    # Another device or runbook is another diagnosis.
    second = lab.add_host("sw-2", OTHER)
    elsewhere = lab.start(runbook, host_id=second)
    assert elsewhere["joined"] is False
    assert lab.start(lab.runbook(cpu()))["joined"] is False
    devices.release.set()
    run = lab.ended(starts[0]["id"])
    assert run["status"] == "finished" and len(devices.sent) == 2
    assert lab.ended(elsewhere["id"])["status"] == "finished"
    assert lab.start(runbook)["id"] > run["id"]


async def test_of_two_servers_starting_at_once_one_gets_the_run(lab):
    runbook = await db.get_diagnosis_runbook(lab.runbook(cpu()))
    host = await db.get_host(lab.host)
    ids = await asyncio.gather(*(db.create_diagnosis_run(runbook, host, started_by="a") for _ in range(4)))
    assert len([i for i in ids if i is not None]) == 1


async def test_a_start_naming_another_path_test_than_the_run_going_on_is_refused(lab, devices):
    first, second = await path_test("to app"), await path_test("to db", "198.51.100.10")
    read = await path_run(first, "reached", [hop(1, "198.51.100.1")])
    devices.hold()
    runbook = lab.runbook(show("show version"), PATH)
    run_id = lab.start(runbook, path_test_id=first)["id"]
    assert devices.reached.wait(10)
    before = lab.admin.get(f"{RUNS}/{run_id}").json()
    assert before["status"] == "running" and before["path_test_id"] == first

    refused = lab.admin.post(RUNS, json=lab.body(runbook, path_test_id=second))
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["message"] == OTHER_PATH_TEST
    assert lab.admin.get(f"{RUNS}/{run_id}").json() == before
    assert [r["id"] for r in lab.admin.get(RUNS).json()["runs"]] == [run_id]

    devices.release.set()
    run = lab.ended(run_id)
    assert run["status"] == "finished" and run["path_test_id"] == first
    assert run["steps"][1]["path_run_id"] == read and len(devices.sent) == 1


def test_a_cancel_ends_the_run_before_its_next_step(lab, devices):
    devices.hold()
    run_id = lab.start(lab.runbook(show("show version"), show("show vlan")))["id"]
    assert devices.reached.wait(10)
    url = f"{RUNS}/{run_id}/cancel"
    other = user_client(lab.admin, "other", features=["jobs", "jobs.write"], write_groups=[lab.group])
    outsider = user_client(lab.admin, "outsider", features=["jobs", "jobs.write"], write_groups=[])
    assert other.post(url).status_code == 403
    assert outsider.post(url).status_code == 404
    assert lab.admin.get(f"{RUNS}/{run_id}").json()["status"] == "running"

    cancelled = made(lab.admin.post(url), 200)
    assert (cancelled["status"], cancelled["finding_code"]) == ("cancelled", "cancelled")
    assert results(cancelled) == ["not_read", "skipped"]
    assert other.get(f"{RUNS}/{run_id}").json() == cancelled
    assert lab.admin.post(url).status_code == 409
    devices.release.set()
    command_run = cancelled["steps"][0]["command_run_id"]
    for _ in range(100):
        if lab.admin.get(f"/api/command-runs/{command_run}").json()["status"] == "success":
            break
        time.sleep(0.05)
    else:
        raise AssertionError("the command already sent did not finish")
    time.sleep(0.2)
    assert lab.admin.get(f"{RUNS}/{run_id}").json() == cancelled and devices.sent == [("show version",)]


def test_a_runbook_changed_or_deleted_meanwhile_leaves_the_run_alone(lab, devices):
    devices.hold()
    runbook = lab.runbook(show("show version"), show("show vlan", on_pass="finish:fine"))
    run_id = lab.start(runbook)["id"]
    assert devices.reached.wait(10)
    assert lab.admin.put(f"{BOOKS}/{runbook}", json=book(cpu(), name="Other")).status_code == 200
    assert lab.admin.delete(f"{BOOKS}/{runbook}").status_code == 200
    devices.release.set()
    run = lab.ended(run_id)
    assert (run["finding_code"], run["runbook_name"], run["runbook_version"]) == ("fine", "Look", 1)
    assert run["runbook_id"] is None and results(run) == ["pass", "pass"]


def test_a_device_deleted_meanwhile_does_not_hang_the_run(lab, devices):
    devices.hold()
    run_id = lab.start(lab.runbook(show("show version"), show("show vlan"), cpu()))["id"]
    assert devices.reached.wait(10)
    assert lab.admin.delete(f"/api/hosts/{lab.host}").status_code == 200
    devices.release.set()
    run = lab.ended(run_id)
    assert run["status"] == "finished" and run["host_id"] is None and run["hostname"] == "sw-1"


# ── Restarts and runs that take too long ─────────────────────────────────────


async def half_done(lab, server="") -> int:
    """A run whose server died in its second step."""
    runbook = await db.get_diagnosis_runbook(lab.runbook(cpu(), show("show version"), cpu()))
    host = await db.get_host(lab.host)
    run_id = await db.create_diagnosis_run(runbook, host, started_by="admin", server=server)
    assert await db.start_diagnosis_step(run_id, 1)
    assert await db.finish_diagnosis_step(run_id, 1, "pass", "kept")
    assert await db.start_diagnosis_step(run_id, 2)
    return run_id


async def test_a_run_cut_off_by_a_crash_is_closed_when_plexus_starts(lab, monkeypatch, request):
    run_id = await half_done(lab)
    await pg_execute("UPDATE diagnosis_runs SET updated_at = '2026-01-01 00:00:00'")
    again = admin_client(monkeypatch, request)
    run = (await db.list_diagnosis_runs(run_id=run_id))[0]
    assert run["finished_at"] and (run["status"], run["finding_code"]) == ("interrupted", "interrupted")
    run = again.get(f"{RUNS}/{run_id}").json()
    assert results(run) == ["pass", "not_read", "skipped"] and run["steps"][0]["summary"] == "kept"


async def test_a_dead_run_neither_hangs_nor_blocks_the_next_start(lab):
    run_id = await half_done(lab)
    # A run another server is working on is left alone.
    assert await db.close_stale_diagnosis_runs() == 0
    assert lab.admin.get(f"{RUNS}/{run_id}").json()["status"] == "running"
    await pg_execute("UPDATE diagnosis_runs SET updated_at = '2026-01-01 00:00:00'")
    started = lab.start(lab.admin.get(f"{RUNS}/{run_id}").json()["runbook_id"])
    assert started["joined"] is False and started["id"] != run_id
    assert lab.admin.get(f"{RUNS}/{run_id}").json()["status"] == "interrupted"
    assert await db.finish_diagnosis_step(run_id, 2, "pass", "too late") is False


class Stops(list):
    """Stands in for ``request``: the test itself stops the app."""

    addfinalizer = list.append


async def test_a_quick_restart_after_a_crash_closes_the_run_at_once(monkeypatch, request, devices, pings):
    stops = Stops()
    lab = Lab(admin_client(monkeypatch, stops))
    assert runner.server_name()
    # Not one of the app's own tasks, so its stop leaves the run as a crash does.
    run_id = await half_done(lab, runner.server_name())
    assert lab.admin.get(f"{RUNS}/{run_id}").json()["status"] == "running"
    stops.pop()()
    assert (await db.list_diagnosis_runs(run_id=run_id))[0]["status"] == "running"

    lab.admin = admin_client(monkeypatch, request)  # now the only server
    run = lab.admin.get(f"{RUNS}/{run_id}").json()
    assert (run["status"], run["finding_code"]) == ("interrupted", "interrupted")
    assert results(run) == ["pass", "not_read", "skipped"] and run["steps"][0]["summary"] == "kept"
    started = lab.start(run["runbook_id"])
    assert started["joined"] is False and started["id"] != run_id
    assert lab.ended(started["id"])["status"] == "finished"


async def test_a_start_leaves_the_runs_of_a_live_server_alone(lab, monkeypatch, request):
    live = await half_done(lab, runner.server_name())  # lab's app goes on
    unnamed = await half_done(lab)  # by a version that stored no server
    again = admin_client(monkeypatch, request)
    for run_id in (live, unnamed):
        run = again.get(f"{RUNS}/{run_id}").json()
        assert run["status"] == "running"
        joined = made(again.post(RUNS, json=lab.body(run["runbook_id"])), 202)
        assert joined["joined"] is True and joined["id"] == run_id


async def test_a_server_takes_its_sign_again_when_its_connection_drops(lab, monkeypatch):
    monkeypatch.setattr(runner, "SIGN_CHECK_SECONDS", 0.05)
    sign = runner.ServerSign()
    await sign.start()
    holder = (
        "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted "
        f"AND classid = {db.SERVER_LOCK_SPACE} AND objid = hashtext($1)::oid"
    )
    try:
        run_id = await half_done(lab, sign.name)
        first = await pg_fetchval(holder, sign.name)
        await pg_execute("SELECT pg_terminate_backend($1)", first)
        for _ in range(200):
            if await pg_fetchval(holder, sign.name) not in (None, first):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("the sign was not taken again")
        assert await db.close_stale_diagnosis_runs(starting=True) == 0
    finally:
        await sign.stop()
    assert await db.close_stale_diagnosis_runs(starting=True) == 1
    assert (await db.list_diagnosis_runs(run_id=run_id))[0]["status"] == "interrupted"


async def launched(lab, *steps) -> tuple[int, asyncio.Future]:
    runbook = await db.get_diagnosis_runbook(lab.runbook(*steps))
    host = await db.get_host(lab.host)
    credential = await db.get_credential_raw(lab.credential)
    run_id = await db.create_diagnosis_run(runbook, host, started_by="admin")
    run = runner.DiagnosisRun(id=run_id, runbook=runbook, host=host, user="admin", credential=credential)
    return run_id, runner.launch(run)


async def test_diagnoses_open_no_more_sessions_than_running_checks_may(lab, devices):
    limit = live_checks.HOST_CONCURRENCY
    runbook = await db.get_diagnosis_runbook(lab.runbook(check()))
    credential = await db.get_credential_raw(lab.credential)
    hosts = [lab.host] + [lab.add_host(f"sw-{n}", f"192.0.2.{100 + n}") for n in range(limit + 1)]

    async def begin(host_id):
        host = await db.get_host(host_id)
        run_id = await db.create_diagnosis_run(runbook, host, started_by="admin")
        run = runner.DiagnosisRun(id=run_id, runbook=runbook, host=host, user="admin", credential=credential)
        return run_id, runner.launch(run)

    async def opened(count):
        for _ in range(200):
            if len(devices.sent) >= count:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)  # time for one too many to open
        assert len(devices.sent) == count

    devices.hold()
    started = [await begin(host_id) for host_id in hosts[:limit]]
    await opened(limit)
    waiting_id, waiting = await begin(hosts[limit])
    last_id, last = await begin(hosts[limit + 1])
    await opened(limit)
    # A run cancelled while it waits signs in to nothing; one cut off keeps its
    # slot until its session has ended.
    await db.finish_diagnosis_run(waiting_id, "cancelled", "cancelled", "Cancelled")
    started[0][1].cancel()
    await asyncio.gather(started[0][1], return_exceptions=True)
    await opened(limit)

    devices.release.set()
    await asyncio.gather(*(task for _, task in started[1:]), waiting, last)
    assert len(devices.sent) == limit + 1
    assert (await db.get_diagnosis_run(waiting_id))["status"] == "cancelled"
    assert (await db.get_diagnosis_run(last_id))["status"] == "finished"


async def test_stopping_plexus_ends_its_runs_at_once(lab, devices):
    devices.hold()
    run_id, _task = await launched(lab, show("show version"), cpu())
    assert await asyncio.to_thread(devices.reached.wait, 10)
    await runner.stop()
    run = await db.get_diagnosis_run(run_id)
    assert (run["status"], run["finding_text"]) == ("interrupted", runner.STOPPED)
    assert results(run) == ["not_read", "skipped"]


async def test_a_run_that_takes_too_long_is_cut_off(lab, devices, monkeypatch):
    devices.hold()
    monkeypatch.setattr(runner, "RUN_SECONDS", 1)
    run_id, task = await launched(lab, show("show version"), cpu())
    await task
    run = await db.get_diagnosis_run(run_id)
    assert (run["status"], run["finding_text"]) == ("interrupted", runner.TOO_LONG)


async def test_an_error_storing_a_step_ends_the_run(lab, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise RuntimeError("invented detail")

    monkeypatch.setattr(db, "finish_diagnosis_step", broken)
    run_id, task = await launched(lab, cpu())
    await task
    run = await db.get_diagnosis_run(run_id)
    assert (run["status"], run["finding_text"]) == ("interrupted", runner.BROKE)


# ── Who, what is refused, retention ──────────────────────────────────────────


def test_who_may_start_and_read_a_run(lab, devices):
    runbook = lab.runbook(cpu())
    run = lab.ended(lab.start(runbook)["id"])
    far = made(lab.admin.post("/api/inventory", json={"name": "far"}))["id"]
    outsider = user_client(lab.admin, "outsider", features=["jobs", "jobs.write"], write_groups=[far])
    reader = user_client(lab.admin, "reader", features=["jobs", "jobs.write"], read_groups=[lab.group])
    viewer = user_client(lab.admin, "viewer", features=["jobs"], read_groups=[lab.group])

    assert outsider.get(f"{RUNS}/{run['id']}").status_code == 404
    assert outsider.get(f"{RUNS}/{run['id']}").json() == outsider.get(f"{RUNS}/987654").json()
    assert outsider.get(RUNS).json() == {"runs": []}
    assert outsider.post(RUNS, json=lab.body(runbook)).status_code == 404
    assert reader.get(f"{RUNS}/{run['id']}").json() == run
    assert reader.post(RUNS, json=lab.body(runbook)).status_code == 403
    assert viewer.post(RUNS, json=lab.body(runbook)).status_code == 403
    assert len(lab.admin.get(RUNS).json()["runs"]) == 1


def test_what_a_start_refuses(lab, devices):
    runbook = lab.runbook(show("show version"))
    junos = lab.add_host("rt-1", OTHER, device_type="juniper_junos")
    no_login = {"runbook_id": runbook, "host_id": lab.host}
    for body, status in (
        (lab.body(987654), 404),
        (lab.body(runbook, host_id=987654), 404),
        (lab.body(runbook, host_id=junos), 400),
        (lab.body(runbook, alert_id=987654), 404),
        (lab.body(runbook, credential_id=987654), 404),
        (no_login, 400),
    ):
        assert lab.admin.post(RUNS, json=body).status_code == status, body
    assert lab.admin.get(RUNS).json() == {"runs": []} and devices.sent == []
    assert lab.admin.get(f"{RUNS}/99999999999").status_code == 404


async def test_a_run_for_an_alert_stays_with_it(lab, devices):
    async def alert(host_id) -> int:
        await db.create_monitoring_alert(
            host_id=host_id,
            poll_id=None,
            alert_type="threshold",
            metric="cpu_percent",
            message="m",
            severity="warning",
            value=1,
            threshold=1,
            dedup_key=f"k{host_id}",
        )
        return max(int(a["id"]) for a in await db.get_monitoring_alerts(limit=10))

    about, elsewhere = await alert(lab.host), await alert(lab.add_host("sw-2", OTHER))
    runbook = lab.runbook(show("show version"))
    assert lab.admin.post(RUNS, json=lab.body(runbook, alert_id=elsewhere)).status_code == 400
    run = lab.ended(lab.start(runbook, alert_id=about)["id"])
    assert run["alert_id"] == about and results(run) == ["pass"]
    assert [r["id"] for r in lab.admin.get(f"{RUNS}?alert_id={about}").json()["runs"]] == [run["id"]]
    assert lab.admin.get(f"{RUNS}?alert_id={elsewhere}").json() == {"runs": []}
    await pg_execute(f"DELETE FROM monitoring_alerts WHERE id = {about}")
    assert lab.admin.get(f"{RUNS}/{run['id']}").status_code == 404


async def test_old_runs_go_with_the_job_history(lab):
    old, new = lab.run(cpu()), lab.run(cpu())
    await pg_execute(f"UPDATE diagnosis_runs SET created_at = '2020-01-01 00:00:00' WHERE id = {old['id']}")
    await app_module._cleanup_expired_jobs()
    assert [r["id"] for r in lab.admin.get(RUNS).json()["runs"]] == [new["id"]]
    assert await db.get_diagnosis_run(old["id"]) is None


def test_starts_and_cancels_are_audited(lab, devices):
    devices.hold()
    run_id = lab.start(lab.runbook(show("show version")))["id"]
    lab.admin.post(f"{RUNS}/{run_id}/cancel")
    events = lab.admin.raw.portal.call(db.get_audit_events, 50)
    assert [e["action"] for e in reversed(events) if e["action"].startswith("diagnosis_run.")] == [
        "diagnosis_run.start",
        "diagnosis_run.cancel",
    ]
