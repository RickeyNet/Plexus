"""``.claude/skills/verify-plexus/seeded_app.py``: the extra per-device rows (its ``extras`` step), and
``start`` and ``stop`` against an in-memory stand-in for Docker."""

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
