"""``.claude/skills/verify-plexus/seeded_app.py``: the extra per-device rows (its ``extras`` step), and
``start`` and ``stop`` against an in-memory stand-in for Docker, and the SSH device ``backend`` runs."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
import routes.database as db

SCRIPT = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "verify-plexus" / "seeded_app.py"
_spec = importlib.util.spec_from_file_location("seeded_app", SCRIPT)
assert _spec is not None and _spec.loader is not None
seeded = importlib.util.module_from_spec(_spec)
sys.modules["seeded_app"] = seeded
_spec.loader.exec_module(seeded)


async def _two_devices() -> None:
    group_id = await db.create_group("Invented group")
    for name, ip, kind in (
        ("inv-rtr-1", "192.0.2.11", "cisco_xe"),
        ("inv-sw-1", "192.0.2.12", "cisco_ios"),
        ("inv-ping-1", "192.0.2.13", "icmp_only"),
    ):
        await db.add_host(group_id, name, ip, kind)


@pytest.mark.asyncio
async def test_extras_give_two_devices_routes_hardware_backups_drift_and_compliance():
    from netcontrol import route_monitor

    await _two_devices()
    made = await seeded.add_extras()
    assert made["hosts"] == ["inv-rtr-1", "inv-sw-1"]  # not the ping-only device
    assert made["vendor_hosts"] == ["inv-ups-1", "inv-nas-1"]
    by_name = {h["hostname"]: h for h in await db.get_all_hosts()}
    for name in ("inv-rtr-1", "inv-sw-1"):
        host = by_name[name]
        hid = host["id"]
        snapshot = await db.get_latest_route_snapshot(hid)
        table = route_monitor.read_table(snapshot["routes_text"], host["device_type"])
        assert table is not None and table.complete
        assert len(await db.list_host_hardware(hid)) == 3
        assert len(await db.get_config_backups(host_id=hid)) == 2
        assert len(await db.get_config_drift_events(host_id=hid)) == 1
        results = await db.get_compliance_scan_results(host_id=hid)
        assert len(results) == 1 and results[0]["failed_rules"] == 1
    # The device page shows the UPS or NAS card by device type, so each reading is on a device of that type.
    for name, kind in (("inv-ups-1", "apc_ups"), ("inv-nas-1", "synology_dsm")):
        host = by_name[name]
        assert host["device_type"] == kind and host["group_id"] == by_name["inv-rtr-1"]["group_id"]
        assert (await db.get_host_vendor_status(host["id"]))["kind"] == kind
        polls = await db.get_monitoring_poll_history(host["id"])
        assert len(polls) == 1 and polls[0]["device_type"] == kind
    for name in ("inv-rtr-1", "inv-sw-1", "inv-ping-1"):
        assert await db.get_host_vendor_status(by_name[name]["id"]) is None
    assert len(await db.get_compliance_assignments()) == 1


@pytest.mark.asyncio
async def test_extras_refuse_a_second_run_and_a_database_without_devices():
    with pytest.raises(seeded.Refused, match="fewer than two"):
        await seeded.add_extras()
    await _two_devices()
    await seeded.add_extras()
    with pytest.raises(seeded.Refused, match="already"):
        await seeded.add_extras()
    assert len(await db.get_compliance_profiles()) == 1


@pytest.mark.asyncio
async def test_extras_fill_the_ipam_software_sync_changes_delegator_and_lab_pages():
    from routes.db import sync as sync_db

    await _two_devices()
    assert (await seeded.add_extras())["pages"] == seeded.PAGE_ROWS
    assert len(await db.list_dhcp_pools()) == 1
    # The IPAM page's DHCP Servers card lists servers, not the monitoring pools: one, off, with its scope.
    servers = await db.list_dhcp_servers()
    assert [(s["name"], s["scope_count"], s["lease_count"]) for s in servers] == [("Invented DHCP", 1, 1)]
    assert await db.list_dhcp_servers(enabled_only=True) == []  # so the app's DHCP sync leaves it alone
    assert [s["subnet"] for s in await db.list_dhcp_scopes(servers[0]["id"])] == ["198.51.100.0/24"]
    subnets = {p["subnet"] for p in await db.list_ipam_known_subnets(None)}
    assert {"198.51.100.0/24", "203.0.113.0/24"} <= subnets
    from netcontrol.routes.software import refresh_software

    await refresh_software(notify=False)  # the app's own refresh must keep the row and its match
    versions = await db.list_software_versions()
    assert len(versions) == 1
    assert versions[0]["name"] == "inv-rtr-1"  # the first routed host, as new-ui.md says
    assert len(await db.list_software_alerts(include_resolved=False)) == 1
    assert len(await sync_db.list_jobs()) == 1
    assert len(await db.get_deployments()) == 1
    assert len(await db.get_risk_analyses()) == 1
    jobs = await db.get_all_jobs()
    assert [j["status"] for j in jobs] == ["success"]  # finished: the app's queue starts a queued job at startup
    assert await db.get_queued_jobs() == []
    environments = await db.list_lab_environments(is_admin=True)
    assert len(environments) == 1
    assert len(await db.list_lab_devices(environments[0]["id"])) == 1


@pytest.mark.asyncio
async def test_extras_give_the_admin_a_default_login_and_a_stand_in_device_with_an_alert():
    from netcontrol import alert_commands
    from netcontrol.managed_targets import may_send_credential
    from netcontrol.routes import state
    from netcontrol.routes.shared import device_login

    await _two_devices()
    assert (await seeded.add_extras())["device"] == "inv-cli-1"
    admin = await db.get_user_by_username("admin")
    assert admin["role"] == "admin"
    stored = await db.get_auth_setting("auth_config")
    credential = await db.get_credential_raw(stored["default_credential_id"])
    # The admin's own, so the credential field offers it; and a password the stand-in device accepts.
    assert credential["owner_id"] == admin["id"] and not credential["is_service"]
    assert (credential["username"], device_login(credential)["password"]) == seeded.LOGIN
    assert state._sanitize_auth_config(stored)["default_credential_id"] == credential["id"]  # as the app reads it
    host = next(h for h in await db.get_all_hosts() if h["hostname"] == "inv-cli-1")
    assert (host["ip_address"], host["device_type"]) == seeded.DEVICE[1:]
    assert may_send_credential(host, {**credential, "is_service": True})  # confirmed: a shared login may go to it
    alerts = [a for a in await db.get_monitoring_alerts() if a["host_id"] == host["id"]]
    assert len(alerts) == 1
    assert alert_commands.commands_for(alerts[0], host["device_type"])  # so Run Show Commands has work


@pytest.mark.asyncio
async def test_extras_add_a_second_user_who_signs_in_and_has_no_monitoring():
    from netcontrol.password_hashing import hash_password, stored_hash_matches

    await _two_devices()
    assert (await seeded.add_extras())["limited_user"] == "limited"
    user = await db.get_user_by_username("limited")
    assert user["role"] == "user" and not user["must_change_password"]
    assert stored_hash_matches(hash_password(seeded.LIMITED[1], user["salt"]), user["password_hash"])
    features = await db.get_user_effective_features(user["id"])
    # In a group, so the app does not fall back to a default set; no monitoring key, read or write.
    assert features == sorted(seeded.LIMITED_FEATURES)
    assert "inventory" in features and not [f for f in features if f.startswith("monitoring")]
    assert (await db.get_user_object_scope(user["id"]))["unrestricted"]  # every device: only the feature refuses


@pytest.mark.asyncio
async def test_extras_add_the_users_of_the_monitoring_gates():
    from netcontrol.password_hashing import hash_password, stored_hash_matches

    await _two_devices()
    assert (await seeded.add_extras())["gate_users"] == ["limited", "readonly", "graphs", "operator"]
    found = {}
    for (name, password), _group, features, _display in seeded.GATE_USERS:
        user = await db.get_user_by_username(name)
        assert user["role"] == "user" and not user["must_change_password"]
        assert stored_hash_matches(hash_password(password, user["salt"]), user["password_hash"])
        assert (await db.get_user_object_scope(user["id"]))["unrestricted"]
        found[name] = await db.get_user_effective_features(user["id"])
        assert found[name] == sorted(features)  # its one group's features, no default set
    # Reads monitoring, may change nothing on it; and no graphs, so Configure shows without Graphs.
    assert "monitoring" in found["readonly"] and "monitoring.write" not in found["readonly"]
    assert "graph-templates" not in found["readonly"]
    # Opens the Monitoring page by graph-templates alone.
    assert "graph-templates" in found["graphs"] and not [f for f in found["graphs"] if f.startswith("monitoring")]
    # May modify monitoring and is no admin: what the app keeps for admins is refused by the role alone.
    assert {"monitoring", "monitoring.write"} <= set(found["operator"])


@pytest.mark.asyncio
async def test_extras_keep_an_admin_the_app_already_made():
    await db.create_user("admin", "hash", "salt", display_name="Theirs", role="admin")
    before = await db.get_user_by_username("admin")
    await _two_devices()
    await seeded.add_extras()
    after = await db.get_user_by_username("admin")
    assert (after["id"], after["display_name"], after["password_hash"]) == (before["id"], "Theirs", "hash")


def test_the_stand_in_device_answers_only_show_commands():
    assert "Invented answer of inv-cli-1 to: show processes cpu" in seeded.device_answer("show  processes cpu ")
    assert seeded.device_answer("terminal length 0") == "" and seeded.device_answer("") == ""
    for line in ("configure terminal", "reload", "write memory"):
        assert seeded.device_answer(line).startswith("% Invalid input")


def test_the_stand_in_device_signs_in_the_invented_login_and_answers_over_ssh(monkeypatch):
    """A real Netmiko session, as the app opens it, through ``route_to_device``."""
    import socket
    import threading

    import netmiko
    from netmiko.exceptions import NetmikoAuthenticationException

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    threading.Thread(target=seeded.serve_device, args=(listener,), daemon=True).start()
    seen = []
    real = netmiko.ConnectHandler
    monkeypatch.setattr(netmiko, "ConnectHandler", lambda **kw: seen.append(kw["host"]) or real(**kw))
    seeded.route_to_device(listener.getsockname()[1])  # wraps the recorder above; monkeypatch puts the real one back
    name, address, kind = seeded.DEVICE
    login = {"device_type": kind, "host": address, "username": seeded.LOGIN[0], "password": seeded.LOGIN[1]}
    try:
        session = netmiko.ConnectHandler(**login)
        try:
            assert session.find_prompt() == f"{name}#"
            assert "to: show version" in session.send_command("show version")
            assert "Invalid input" in session.send_command("reload")
        finally:
            session.disconnect()
        with pytest.raises(NetmikoAuthenticationException):
            netmiko.ConnectHandler(**{**login, "password": "wrong"})
        assert seen == ["127.0.0.1", "127.0.0.1"]
        monkeypatch.setattr(netmiko, "ConnectHandler", lambda **kw: kw)
        seeded.route_to_device(1)
        assert netmiko.ConnectHandler(host="192.0.2.71") == {"host": "192.0.2.71"}  # another address: untouched
    finally:
        listener.close()


def test_backend_refuses_an_unknown_or_unfilled_sweep_before_starting_anything(docker, capsys):
    assert seeded.main(["backend", "--port", "1"]) == 2
    assert "0 sweeps are running" in capsys.readouterr().err
    seeded.STATE_DIR.mkdir()
    seeded.state_file("dead").write_text('{"id": "dead", "kind": "container"}', encoding="utf-8")  # killed mid-fill
    assert seeded.main(["backend", "--port", "1", "--id", "dead"]) == 2
    assert "never filled" in capsys.readouterr().err
    assert seeded.main(["backend", "--port", "1", "--id", "nope"]) == 2
    assert "no sweep nope" in capsys.readouterr().err


HINT = "\n\nRun 'docker run --help' for more information\n"  # Docker ends a failed run with this line


class FakeDocker:
    """Stands in for ``seeded.run``: keeps containers in a dict and answers the docker commands the helper uses."""

    def __init__(self) -> None:
        self.containers: dict[str, dict] = {}
        self.calls: list[list[str]] = []
        self.run_errors: list[str] = []  # each makes one ``docker run`` fail, leaving a half-made container
        self.works = True

    def verbs(self) -> list[str]:
        return [call[0] for call in self.calls]

    def __call__(self, args, *, timeout=120, env=None):
        assert args[0] == "docker", args
        self.calls.append(list(args[1:]))
        verb, name = args[1], args[-1]
        code, out, err = 0, "", ""
        if verb == "ps":
            code = 0 if self.works else 1
        elif verb == "inspect":
            if name not in self.containers:
                code = 1
            else:
                out = self.containers[name]["label"] if "Labels" in args[3] else f"/{name}"
        elif verb == "run":
            name = args[args.index("--name") + 1]
            port = int(args[args.index("-p") + 1].split(":")[1])
            label = "1" if seeded.LABEL in args else ""
            if self.run_errors:
                code, err = 125, self.run_errors.pop(0)
                self.containers[name] = {"label": label, "port": None}
            else:
                self.containers[name] = {"label": label, "port": port}
        elif verb == "rm":
            code = 0 if self.containers.pop(name, None) else 1
        elif verb == "exec":
            out = "1\n"
        return subprocess.CompletedProcess(args, code, out, err)


@pytest.fixture
def docker(monkeypatch, tmp_path):
    fake = FakeDocker()
    ports = iter(range(40001, 40100))
    monkeypatch.setattr(seeded, "run", fake)
    monkeypatch.setattr(seeded, "free_port", lambda: next(ports))
    monkeypatch.setattr(seeded, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(seeded, "fill", lambda url: {"devices": {"switches": 20}})
    monkeypatch.setattr(seeded, "run_extras", lambda url: {"hosts": []})
    monkeypatch.delenv(seeded.SERVER_VARIABLE, raising=False)
    return fake


def _state_files() -> list[str]:
    return sorted(p.name for p in seeded.STATE_DIR.glob("*.json"))


@pytest.mark.parametrize("text", seeded.PORT_TAKEN)
def test_start_tries_another_port_when_the_port_was_taken_before_docker_bound_it(docker, text):
    docker.run_errors = [f"docker: Error response from daemon: Bind for 127.0.0.1:40001 failed: {text}{HINT}"]
    assert seeded.start_container("abc", "plexus_scratch_abc") == ("plexus-seeded-abc", 40002)
    assert docker.verbs() == ["inspect", "run", "rm", "run"]  # the half-made container goes before the retry
    assert docker.containers == {"plexus-seeded-abc": {"label": "1", "port": 40002}}


def test_start_stops_after_five_taken_ports_and_at_once_on_any_other_error(docker):
    docker.run_errors = [f"docker: Bind for 127.0.0.1:1 failed: port is already allocated{HINT}"] * 5
    with pytest.raises(seeded.Refused, match="port is already allocated"):
        seeded.start_container("abc", "plexus_scratch_abc")
    assert docker.verbs().count("run") == 5 and docker.containers == {}
    docker.calls.clear()
    docker.run_errors = [f"docker: Error response from daemon: pull access denied{HINT}"]
    with pytest.raises(seeded.Refused, match="pull access denied"):  # the error, not Docker's closing hint
        seeded.start_container("abc", "plexus_scratch_abc")
    assert docker.verbs().count("run") == 1 and docker.containers == {}


def test_start_refuses_a_container_name_in_use_and_leaves_that_container_alone(docker, capsys):
    theirs = {"label": "", "port": 5432}
    docker.containers["plexus-seeded-abc"] = dict(theirs)
    assert seeded.main(["start", "--id", "abc"]) == 2
    assert "plexus-seeded-abc already exists" in capsys.readouterr().err
    assert docker.containers == {"plexus-seeded-abc": theirs}
    assert "run" not in docker.verbs() and "rm" not in docker.verbs()
    assert _state_files() == []


@pytest.mark.parametrize("error", [seeded.Refused("the load tool failed: invented"), KeyboardInterrupt()])
def test_a_failed_or_interrupted_fill_removes_the_container_and_its_state_file(docker, monkeypatch, capsys, error):
    def fail(url):
        assert _state_files() == ["abc.json"]  # written before the fill, so the cleanup can find the container
        raise error

    monkeypatch.setattr(seeded, "fill", fail)
    assert seeded.main(["start", "--id", "abc"]) == 2
    assert docker.containers == {} and _state_files() == []
    assert "APP_DATABASE_URL" not in capsys.readouterr().out


def test_a_failed_fill_on_a_given_server_drops_the_database_it_made(docker, monkeypatch):
    statements = []
    monkeypatch.setattr(seeded, "admin_sql", lambda server, sql: statements.append((server, sql.split()[0])))
    monkeypatch.setattr(seeded, "run_extras", lambda url: (_ for _ in ()).throw(seeded.Refused("invented")))
    server = "postgresql://invented@127.0.0.1:5999/postgres"
    assert seeded.main(["start", "--id", "abc", "--pg-server", server]) == 2
    assert statements == [(server, "CREATE"), (server, "DROP")]
    assert _state_files() == [] and docker.calls == []  # a given server: Docker is not asked


def test_two_sweeps_get_their_own_container_port_and_database_and_stop_takes_one(docker, capsys):
    assert seeded.main(["start", "--id", "aaa"]) == 0
    assert seeded.main(["start", "--id", "bbb"]) == 0
    states = seeded.read_states()
    assert sorted(states) == ["aaa", "bbb"]
    for key in ("container", "port", "database", "url"):
        assert states["aaa"][key] != states["bbb"][key]
    capsys.readouterr()
    assert seeded.main(["start", "--id", "bbb"]) == 2  # a running sweep's id: refused, and not cleaned up
    assert "bbb is already running" in capsys.readouterr().err
    assert seeded.main(["stop"]) == 2
    assert "2 sweeps are running (aaa, bbb)" in capsys.readouterr().err
    assert sorted(docker.containers) == ["plexus-seeded-aaa", "plexus-seeded-bbb"]
    assert seeded.main(["stop", "aaa"]) == 0
    assert sorted(docker.containers) == ["plexus-seeded-bbb"] and _state_files() == ["bbb.json"]
    assert seeded.main(["stop"]) == 0  # one left: no id needed
    assert docker.containers == {} and _state_files() == []


def test_stop_cleans_up_a_start_that_was_killed_and_never_removes_an_unlabelled_container(docker, capsys):
    seeded.STATE_DIR.mkdir()
    for ident, label in (("dead", "1"), ("other", "")):
        # What a start killed during its fill leaves: a state file with no url, and the container.
        state = {"id": ident, "database": f"plexus_scratch_{ident}", "kind": "container"}
        state |= {"container": f"plexus-seeded-{ident}", "port": 40001}
        seeded.state_file(ident).write_text(seeded.json.dumps(state), encoding="utf-8")
        docker.containers[f"plexus-seeded-{ident}"] = {"label": label, "port": 40001}
    (seeded.STATE_DIR / "old.json").write_text("{half a file", encoding="utf-8")  # unreadable: skipped
    assert seeded.main(["list"]) == 0
    assert "dead\tplexus-seeded-dead\t(not filled)" in capsys.readouterr().out
    assert seeded.main(["stop", "dead"]) == 0
    assert seeded.main(["stop", "other"]) == 2
    assert "does not carry the seeded_app label" in capsys.readouterr().err
    assert sorted(docker.containers) == ["plexus-seeded-other"]
    assert seeded.main(["stop", "old"]) == 2  # nothing to act on


def test_start_without_docker_and_without_a_server_makes_nothing(docker, capsys):
    docker.works = False
    assert seeded.main(["start", "--id", "abc"]) == 2
    assert "Docker is not running" in capsys.readouterr().err
    assert docker.verbs() == ["ps"] and _state_files() == []
