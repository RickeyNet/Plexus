"""The command runner: the per-driver allow list, a run stored per host, two
runs compared, and who may start and read one. SSH is a fake reader."""

from __future__ import annotations

import asyncio
import time

import netcontrol.routes.command_runs as runs
import pytest
import routes.database as db
from netcontrol.drivers import get_driver, registered_device_types
from netcontrol.drivers.show_commands import SET_LABELS, command_rejected, normalise_command
from netcontrol.routes.config_visibility import mask_config_text

from mcp_helpers import admin_client, user_client
from pg_raw import execute as pg_execute

API = "/api/command-runs"
DRIVERS = [t for t in registered_device_types() if get_driver(t).show_commands.allowed]


# ── The allow list ───────────────────────────────────────────────────────────


def test_every_platform_with_a_command_line_has_an_allow_list():
    for device_type in registered_device_types():
        driver = get_driver(device_type)
        assert bool(driver.show_commands.allowed) == driver.cli, device_type
        assert bool(driver.show_commands.sets) == driver.cli, device_type


def test_the_boot_password_in_eos_boot_settings_is_masked():
    reply = "Software image: flash:/EOS-4.32.4M.swi\nAboot password (encrypted): $1$invented$notarealhash\n"
    masked = mask_config_text(reply, keep_lines=True)
    assert "notarealhash" not in masked and "EOS-4.32.4M.swi" in masked


@pytest.mark.parametrize("device_type", DRIVERS)
def test_allow_lists_hold_only_read_commands(device_type):
    allowed = get_driver(device_type).show_commands
    for command in allowed.allowed:
        assert command.split()[0] in ("show", "get"), command
        assert command == normalise_command(command) and len(command.split()) >= 2
        if command == "show configuration session summary":
            continue  # names the open sessions, prints none of their configuration
        if command == "show config files":
            continue  # ArubaOS-Switch: names the saved files, prints none of their contents
        if (device_type, command) == ("arista_eos", "show boot-config"):
            continue  # the boot settings only; its password hash is masked (test below)
        # Whole configurations are Config Backups' job, with its own masking.
        assert not any(word in command for word in ("config", "tech", "diag", "debug")), command
    for key, commands in allowed.sets.items():
        assert key in SET_LABELS
        assert commands and all(allowed.allows(command) for command in commands), key


@pytest.mark.parametrize("device_type", DRIVERS)
@pytest.mark.parametrize(
    "command",
    [
        "configure terminal",
        "conf t",
        "config system global",
        "reload",
        "write memory",
        "clear counters",
        "debug all",
        "delete flash:image.bin",
        "execute reboot",
        "request system reboot",
        "show",
        "show running-config",
        "show startup-config",
        "show configuration",
        "show config running",
        "show tech-support",
        "sh ver",
        "showversion",
        "",
    ],
)
def test_other_commands_are_refused_on_every_platform(device_type, command):
    assert not get_driver(device_type).show_commands.allows(command)


@pytest.mark.parametrize(
    "command",
    [
        "show version | redirect flash:out.txt",
        "show version|tee flash:out.txt",
        "show version > bootflash:out",
        "show version ; reload",
        "show version && reload",
        "show version\nreload",
        "show version\r\nconfigure terminal",
        "show version\treload",
        "show version ?",
        "show version `reload`",
        "show version $(reload)",
        "show version -f",
        "show version\x03",
        "show version\n",
        "show version " + "x" * 300,
    ],
)
def test_text_around_an_allowed_command_is_refused(command):
    assert get_driver("cisco_xe").show_commands.allows("show version")
    assert not get_driver("cisco_xe").show_commands.allows(command)


def test_arguments_spacing_and_case_are_accepted():
    allowed = get_driver("cisco_xe").show_commands
    assert allowed.allows("show ip route vrf BLUE 192.0.2.0")
    assert allowed.allows("  Show   Interfaces  GigabitEthernet1/0/1 ")
    assert normalise_command("  show   version ") == "show version"
    # A ``*`` stands for one word, so ``show file`` prints no file.
    nxos = get_driver("cisco_nxos").show_commands
    assert nxos.allows("show file bootflash:nxos64-cs.10.6.2.F.bin md5sum")
    assert not nxos.allows("show file bootflash:backup.cfg")
    assert not nxos.allows("show file bootflash:backup.cfg bootflash:other.cfg md5sum")
    assert not nxos.allows("show file")
    assert not nxos.allows("show configuration session")
    # An allowed command is matched by whole words.
    assert not allowed.allows("show versions")


def test_a_rejected_command_is_told_from_an_answer():
    assert command_rejected("   ^\n% Invalid input detected at '^' marker.")
    assert command_rejected("Unknown command: lldp")
    assert not command_rejected("% BGP not active")
    assert not command_rejected("")
    assert not command_rejected("Example OS Software, Version 1.0\n" + "x" * 500 + "\nsyntax error")


def test_plan_uses_each_platforms_own_commands():
    send, refused = runs.plan_host("juniper_junos", ["interfaces"], ["show version", "show ip route"])
    assert send == ["show interfaces terse", "show interfaces descriptions", "show interfaces", "show version"]
    assert refused == ["show ip route"]


# ── Runs ─────────────────────────────────────────────────────────────────────


class FakeDevices:
    """Stands in for ``_read_show_commands``: answers by address and command."""

    def __init__(self):
        self.sent: list[tuple[str, tuple[str, ...]]] = []
        self.answers: dict[tuple[str, str], tuple[str, str]] = {}
        self.down: dict[str, Exception] = {}

    def __call__(self, host, credential, commands, **options):
        assert options["autodetect"] is False
        self.sent.append((host["ip_address"], commands))
        if host["ip_address"] in self.down:
            raise self.down[host["ip_address"]]
        default = "answer of {}"
        return {c: self.answers.get((host["ip_address"], c), (default.format(c), "")) for c in commands}


@pytest.fixture
def devices(monkeypatch):
    fake = FakeDevices()
    monkeypatch.setattr(runs, "_read_show_commands", fake)
    return fake


@pytest.fixture
def admin(monkeypatch, request, devices):
    return admin_client(monkeypatch, request)


def _group(admin, name: str, hosts: list[tuple[str, str, str]]) -> tuple[int, list[int]]:
    created = admin.post("/api/inventory", json={"name": name})
    assert created.status_code == 201, created.text
    group_id = int(created.json()["id"])
    ids = []
    for hostname, address, device_type in hosts:
        body = {"hostname": hostname, "ip_address": address, "device_type": device_type}
        added = admin.post(f"/api/inventory/{group_id}/hosts", json=body)
        assert added.status_code == 201, added.text
        ids.append(int(added.json()["id"]))
    return group_id, ids


def _credential(client, name: str = "lab login") -> int:
    made = client.post("/api/credentials", json={"name": name, "username": "reader", "password": "invented-pass-1"})
    assert made.status_code == 201, made.text
    return int(made.json()["id"])


def _finished(client, run_id: int) -> dict:
    for _ in range(100):
        run = client.get(f"{API}/{run_id}").json()
        if run["status"] != "running":
            return run
        time.sleep(0.05)
    raise AssertionError("the run did not finish")


def _start(client, **body) -> dict:
    started = client.post(API, json=body)
    assert started.status_code == 202, started.text
    return _finished(client, started.json()["id"])


def test_a_group_run_stores_each_hosts_output(admin, devices):
    group_id, (switch, router, ups, down) = _group(
        admin,
        "lab-mixed",
        [
            ("sw-1", "192.0.2.11", "cisco_xe"),
            ("rt-1", "192.0.2.12", "juniper_junos"),
            ("ups-1", "192.0.2.13", "apc_ups"),
            ("sw-2", "192.0.2.14", "cisco_xe"),
        ],
    )
    credential = _credential(admin)
    devices.down["192.0.2.14"] = TimeoutError("192.0.2.14 did not answer")
    devices.answers[("192.0.2.11", "show ip route")] = ("route a  \r\nroute b\x00\r\n", "")

    run = _start(
        admin,
        name="before",
        group_id=group_id,
        sets=["neighbors"],
        commands=["show  ip route"],
        credential_id=credential,
    )

    assert run["status"] == "partial" and run["group_name"] == "lab-mixed" and run["name"] == "before"
    assert run["commands"] == ["show ip route"] and run["sets"] == ["neighbors"]
    states = {h["host_id"]: (h["status"], h["error"]) for h in run["hosts"]}
    assert states == {
        switch: ("success", ""),
        router: ("partial", ""),
        ups: ("skipped", "This device type has no command line"),
        down: ("failed", "No answer over SSH"),
    }
    sent = dict(devices.sent)
    assert sent["192.0.2.11"] == (
        "show cdp neighbors detail",
        "show lldp neighbors detail",
        "show ip arp",
        "show ip route",
    )
    # Junos has no "show ip route": recorded, never sent.
    assert sent["192.0.2.12"] == ("show lldp neighbors", "show arp no-resolve")
    assert "192.0.2.13" not in sent

    rows = {h["host_id"]: h["id"] for h in run["hosts"]}
    detail = admin.get(f"{API}/{run['id']}/hosts/{rows[switch]}").json()
    assert detail["outputs"][-1]["output"] == "route a\nroute b"
    refused = admin.get(f"{API}/{run['id']}/hosts/{rows[router]}").json()["outputs"][-1]
    assert (refused["command"], refused["status"], refused["output"]) == ("show ip route", "not_allowed", "")

    listed = admin.get(API).json()
    assert [r["id"] for r in listed] == [run["id"]]
    assert (listed[0]["hosts_total"], listed[0]["hosts_ok"], listed[0]["hosts_skipped"]) == (4, 1, 1)


def test_a_command_outside_the_allow_list_is_refused(admin, devices):
    _, (host,) = _group(admin, "lab", [("sw-1", "192.0.2.21", "cisco_xe")])
    credential = _credential(admin)
    for command in ("reload", "configure terminal", "show running-config", "show version | redirect flash:x"):
        answer = admin.post(
            API, json={"host_ids": [host], "commands": ["show version", command], "credential_id": credential}
        )
        assert answer.status_code == 400, command
    assert devices.sent == [] and admin.get(API).json() == []


async def test_the_reader_checks_the_allow_list_again(devices):
    host = {"id": 1, "ip_address": "192.0.2.22", "device_type": "cisco_xe"}
    status, error, _ = await runs._read_host(host, {}, ["show version", "reload"], [])
    assert (status, error) == ("failed", runs.NOT_ALLOWED) and devices.sent == []


def test_bad_requests_start_nothing(admin, devices):
    group_id, (host, ping_only) = _group(
        admin, "lab", [("sw-1", "192.0.2.31", "cisco_xe"), ("printer", "192.0.2.32", "icmp_only")]
    )
    credential = _credential(admin)
    good = {"host_ids": [host], "commands": ["show version"], "credential_id": credential}
    cases = [
        ({**good, "commands": []}, 400),
        ({**good, "sets": ["nonsense"]}, 400),
        ({**good, "host_ids": []}, 400),
        ({**good, "group_id": group_id}, 400),
        ({**good, "host_ids": [987654]}, 404),
        ({**good, "host_ids": [], "group_id": 987654}, 404),
        ({**good, "host_ids": [ping_only], "sets": ["system"], "commands": []}, 400),
        ({**good, "credential_id": 987654}, 404),
        ({**good, "commands": ["show version"] * 21}, 422),
    ]
    for body, expected in cases:
        answer = admin.post(API, json=body)
        assert answer.status_code == expected, (body, answer.text)
    assert devices.sent == [] and admin.get(API).json() == []


def test_failed_commands_are_told_apart(admin, devices):
    _, (host,) = _group(admin, "lab", [("sw-1", "192.0.2.41", "cisco_xe")])
    devices.answers[("192.0.2.41", "show vlan")] = ("", "ReadTimeout")
    devices.answers[("192.0.2.41", "show vrf")] = ("  ^\n% Invalid input detected at '^' marker.", "")
    devices.answers[("192.0.2.41", "show clock")] = ("x" * (runs.MAX_OUTPUT_CHARS + 5), "")
    run = _start(
        admin,
        host_ids=[host],
        commands=["show version", "show vlan", "show vrf", "show clock"],
        credential_id=_credential(admin),
    )
    detail = admin.get(f"{API}/{run['id']}/hosts/{run['hosts'][0]['id']}").json()
    assert detail["status"] == "partial"
    assert [(o["command"], o["status"], o["error"], o["truncated"]) for o in detail["outputs"]] == [
        ("show version", "ok", "", False),
        ("show vlan", "failed", "The device did not finish answering in time", False),
        ("show vrf", "failed", "The device does not accept this command", False),
        ("show clock", "ok", "", True),
    ]
    assert len(detail["outputs"][3]["output"]) == runs.MAX_OUTPUT_CHARS


def test_two_runs_are_compared(admin, devices):
    _, (one, two) = _group(admin, "lab", [("sw-1", "192.0.2.51", "cisco_xe"), ("sw-2", "192.0.2.52", "cisco_xe")])
    credential = _credential(admin)
    devices.answers[("192.0.2.51", "show ip route")] = ("route a\nroute b", "")
    commands = ["show version", "show ip route", "show vlan"]
    before = _start(admin, host_ids=[one, two], commands=commands, credential_id=credential)
    devices.answers[("192.0.2.51", "show ip route")] = ("route a\nroute c", "")
    devices.answers[("192.0.2.52", "show version")] = ("", "ReadTimeout")
    after = _start(
        admin, host_ids=[one, two], commands=["show version", "show ip route", "show vrf"], credential_id=credential
    )

    compared = admin.get(f"{API}/{before['id']}/compare/{after['id']}").json()
    assert compared["base"]["id"] == before["id"] and compared["other"]["id"] == after["id"]
    result = {(r["host_id"], r["command"]): r["result"] for r in compared["rows"]}
    assert result == {
        (one, "show version"): "same",
        (one, "show ip route"): "changed",
        (one, "show vlan"): "only_base",
        (one, "show vrf"): "only_other",
        (two, "show version"): "not_compared",
        (two, "show ip route"): "same",
        (two, "show vlan"): "only_base",
        (two, "show vrf"): "only_other",
    }
    host = admin.get(f"{API}/{before['id']}/compare/{after['id']}/hosts/{one}").json()
    assert [(d["command"], d["added"], d["removed"]) for d in host["diffs"]] == [("show ip route", 1, 1)]
    assert "-route b\n+route c\n" in host["diffs"][0]["diff"]
    assert admin.get(f"{API}/{before['id']}/compare/987654").status_code == 404


def test_who_may_run_and_read(admin, devices):
    mine, (my_host,) = _group(admin, "site-a", [("sw-a", "192.0.2.61", "cisco_xe")])
    other, (other_host,) = _group(admin, "site-b", [("sw-b", "192.0.2.62", "cisco_xe")])
    secret = "SNMP community string: invented-community\nsnmp-server community invented-community RO"
    devices.answers[("192.0.2.61", "show version")] = (secret, "")
    both = _start(admin, host_ids=[my_host, other_host], commands=["show version"], credential_id=_credential(admin))
    theirs = _start(admin, group_id=other, commands=["show version"], credential_id=_credential(admin, "second"))
    rows = {h["host_id"]: h["id"] for h in both["hosts"]}
    sent = len(devices.sent)

    assert user_client(admin, "no-jobs", features=["inventory"]).get(API).status_code == 403

    features = ["jobs", "jobs.write", "credentials", "credentials.write", "inventory"]
    viewer = user_client(admin, "viewer", features=["jobs"], read_groups=[mine])
    assert viewer.post(API, json={"host_ids": [my_host], "commands": ["show version"]}).status_code == 403
    listed = viewer.get(API).json()
    assert [(r["id"], r["hosts_total"]) for r in listed] == [(both["id"], 1)]
    seen = viewer.get(f"{API}/{both['id']}").json()
    assert [h["host_id"] for h in seen["hosts"]] == [my_host]
    detail = viewer.get(f"{API}/{both['id']}/hosts/{rows[my_host]}").json()
    assert detail["secrets_masked"] is True and "community invented-community" not in detail["outputs"][0]["output"]
    raw = admin.get(f"{API}/{both['id']}/hosts/{rows[my_host]}").json()
    assert raw["secrets_masked"] is False and "community invented-community RO" in raw["outputs"][0]["output"]

    # Out of scope answers as an unknown id does.
    for path in (
        f"/{theirs['id']}",
        f"/{both['id']}/hosts/{rows[other_host]}",
        f"/{theirs['id']}/hosts/{theirs['hosts'][0]['id']}",
        f"/{both['id']}/compare/{theirs['id']}",
        f"/{both['id']}/compare/{theirs['id']}/hosts/{other_host}",
    ):
        hidden = viewer.get(API + path)
        assert hidden.status_code == 404, path
    assert viewer.get(f"{API}/{theirs['id']}").json() == viewer.get(f"{API}/987654").json()
    compared = viewer.get(f"{API}/{both['id']}/compare/{both['id']}").json()
    assert {r["host_id"] for r in compared["rows"]} == {my_host}

    operator = user_client(admin, "operator", features=features, write_groups=[mine])
    login = _credential(operator, "operator login")
    body = {"commands": ["show version"], "credential_id": login}
    assert operator.post(API, json={**body, "host_ids": [other_host]}).status_code == 404
    assert operator.post(API, json={**body, "host_ids": [my_host, other_host]}).status_code == 404
    assert operator.post(API, json={**body, "group_id": other}).status_code == 404
    reader = user_client(admin, "reader", features=features, read_groups=[mine])
    readers = {"commands": ["show version"], "credential_id": _credential(reader, "reader login")}
    assert reader.post(API, json={**readers, "host_ids": [my_host]}).status_code == 403
    # Another user's credential is not theirs to use.
    assert operator.post(API, json={**readers, "host_ids": [my_host]}).status_code == 403
    assert len(devices.sent) == sent

    # This client runs each request on a loop of its own, so only the start is
    # looked at here; the runs above were followed to their end.
    started = operator.post(API, json={**body, "group_id": mine})
    assert started.status_code == 202, started.text
    assert admin.get(f"{API}/{started.json()['id']}").json()["created_by"] == "operator"


def test_the_number_of_runs_at_once_is_limited(admin, devices, monkeypatch):
    _, (host,) = _group(admin, "lab", [("sw-1", "192.0.2.71", "cisco_xe")])
    monkeypatch.setattr(runs, "MAX_ACTIVE_RUNS", 0)
    body = {"host_ids": [host], "commands": ["show version"], "credential_id": _credential(admin)}
    assert admin.post(API, json=body).status_code == 429
    assert devices.sent == []


def test_catalog_names_each_platform(admin):
    body = admin.get(f"{API}/catalog").json()
    assert [s["key"] for s in body["sets"]] == list(SET_LABELS)
    platforms = {p["label"]: p for p in body["platforms"]}
    assert platforms["Cisco NX-OS"]["device_types"] == ["cisco_nxos", "cisco_nxos_ssh"]
    assert "show vpc" in platforms["Cisco NX-OS"]["allowed"]


# ── Storage ──────────────────────────────────────────────────────────────────


async def _stored_run(status_hosts: int = 1) -> int:
    group_id = await db.create_group("stored", "")
    hosts = [
        {
            "id": await db.add_host(group_id, f"sw-{n}", f"192.0.2.{80 + n}", "cisco_xe"),
            "hostname": f"sw-{n}",
            "ip_address": f"192.0.2.{80 + n}",
            "device_type": "cisco_xe",
        }
        for n in range(status_hosts)
    ]
    run_id, _ = await db.create_command_run(
        name="", group_id=group_id, sets=[], commands=["show version"], created_by="admin", hosts=hosts
    )
    return run_id


async def test_a_run_whose_server_stopped_reads_as_interrupted():
    await db.init_db()
    run_id = await _stored_run()
    assert (await db.get_command_run(run_id))["status"] == "running"
    assert await db.count_active_command_runs() == 1
    await pg_execute("UPDATE command_runs SET updated_at = '2026-01-01 00:00:00' WHERE id = $1", run_id)
    run = await db.get_command_run(run_id)
    assert run["status"] == "interrupted" and run["hosts"][0]["status"] == "interrupted"
    assert await db.count_active_command_runs() == 0


async def test_a_run_closes_hosts_it_did_not_read():
    await db.init_db()
    run_id = await _stored_run()
    assert await db.finish_command_run(run_id) == "failed"
    assert (await db.get_command_run(run_id))["hosts"][0]["status"] == "failed"


async def test_one_hosts_storage_error_does_not_end_the_run(monkeypatch, devices):
    await db.init_db()
    run_id = await _stored_run(2)
    run = await db.get_command_run(run_id)
    first = run["hosts"][0]["id"]
    real = db.start_command_run_host

    async def start(run_host_id):
        if run_host_id == first:
            raise RuntimeError("database went away")
        await real(run_host_id)

    monkeypatch.setattr(db, "start_command_run_host", start)
    work = [(h["id"], {**h, "id": h["host_id"]}, ["show version"], []) for h in run["hosts"]]
    assert await asyncio.wait_for(runs.execute_run(run_id, work, {}), 20) == "partial"


async def test_old_runs_go_with_their_output():
    await db.init_db()
    old, new = await _stored_run(), None
    await pg_execute("UPDATE command_runs SET created_at = '2026-01-01 00:00:00' WHERE id = $1", old)
    group = (await db.get_command_run(old))["group_id"]
    new, _ = await db.create_command_run(name="", group_id=group, sets=[], commands=[], created_by="admin", hosts=[])
    assert await db.delete_expired_command_runs(30) == 1
    assert await db.get_command_run(old) is None
    assert new != old
