#!/usr/bin/env python3
"""Make a scratch Plexus database that holds an invented company, for page sweeps.

Helper of the verify-plexus skill (``.claude/skills/verify-plexus/SKILL.md``). Run it
from the repo root with the repo's ``.venv`` Python.

``start``  runs a ``postgres:16-alpine`` container on a free 127.0.0.1 port with a
           database named ``plexus_scratch_<id>``, fills it with ``tools/load_scratch.py``
           (20 switches, 3 routers, 2 firewalls, 5 access points, 5 API devices, 5 cloud
           resources, a minute of syslog and flow records), adds the per-device rows
           the load tool does not make (``extras``, below) and prints the
           ``APP_DATABASE_URL`` to launch the backend with. Fill comes BEFORE the app's
           first start: the load tool refuses a database that holds a host it did not
           make, and a fresh database gets the 16 demo hosts when the app starts. A filled
           database has inventory groups, so the app does not seed it, and then creates
           only the dev admin.
``extras`` is the last step of ``start`` (it also runs alone: ``seeded_app.py extras
           <database url>``, on a filled database, once). It gives two devices (the first two
           by name that read the route table below) a route table, hardware components, two
           config backups, a config drift event and a compliance scan result. It adds a UPS device
           (inv-ups-1) and a NAS device (inv-nas-1), each with a poll and its vendor reading. It adds a
           compliance profile and its assignment, and one invented login for the assignment.
           That login belongs to the dev admin (made here when missing) and is the default
           credential. It adds a second sign-in, limited / invented-limited, a user whose one access group
           (Invented no monitoring: dashboard, inventory, topology) leaves `monitoring` out, for gate checks,
           and three more: readonly / invented-readonly (`monitoring` without `monitoring.write`),
           graphs / invented-graphs (`graph-templates` alone of the Monitoring page's features) and
           operator / invented-operator (`monitoring` and `monitoring.write`, no admin).
           It adds the stand-in device inv-cli-1 (192.0.2.70) with one open CPU alert.
           It also adds one invented row set each for the IPAM (subnets and a DHCP server with a scope), Software
           (a version and an advisory match), Sync, Changes, Delegator and Lab pages.
           It writes through the app's own functions, with invented names and 192.0.2.0/24.
``backend`` starts the app on a filled database (``seeded_app.py backend --port <api> [--id <id>]``, in
           place of ``templates/run.py``), with a small SSH device inside the same process: sessions
           the app opens to inv-cli-1 reach it on a free 127.0.0.1 port, sign in with the invented
           login and get an invented answer to every show command. Nothing else is redirected, and
           it ends with the app. Run it from the checkout ``start`` ran in (the login is encrypted
           with that checkout's key file).
``stop``   removes the container ``start`` made (or drops the database it made) and its
           state file. Nothing else: it checks the container's label first.

Without Docker (``docker ps`` fails) ``start --pg-server postgresql://user@127.0.0.1:<port>/postgres``
(or ``PLEXUS_SCRATCH_PG_SERVER``) uses a server you already started (run-tests-locally
skill, steps 6-7): it creates the database there and ``stop`` drops it. The server is
never stopped.

Several sweeps may run at once: every ``start`` gets its own id, container, port and
database, and a state file in the ``plexus-seeded-app`` folder of the system temp
folder. ``stop`` with no id works only while exactly one state file exists.

    .venv/Scripts/python.exe .claude/skills/verify-plexus/seeded_app.py start
    .venv/Scripts/python.exe .claude/skills/verify-plexus/seeded_app.py backend --port <api> [--id <id>]
    .venv/Scripts/python.exe .claude/skills/verify-plexus/seeded_app.py stop [<id>]
    .venv/Scripts/python.exe .claude/skills/verify-plexus/seeded_app.py list

Exit codes: 0 done, 2 refused or failed (nothing is left running).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]
STATE_DIR = Path(tempfile.gettempdir()) / "plexus-seeded-app"
IMAGE = "postgres:16-alpine"
LABEL = "plexus-seeded-app=1"
USER = "plexus"
SERVER_VARIABLE = "PLEXUS_SCRATCH_PG_SERVER"
PORT_TAKEN = ("port is already allocated", "address already in use", "ports are not available")
LOAD_ARGS = [
    "--switches", "20", "--routers", "3", "--firewalls", "2", "--access-points", "5",
    "--api-devices", "5", "--cloud-resources", "5",
    "--syslog-rate", "5", "--flow-rate", "10", "--duration", "60",
]  # fmt: skip


class Refused(Exception):
    pass


def run(args: list[str], *, timeout: float = 120, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    # MSYS_NO_PATHCONV: Git Bash must not rewrite a /path argument for docker.
    full_env = {**os.environ, "MSYS_NO_PATHCONV": "1", **(env or {})}
    try:
        return subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, env=full_env, encoding="utf-8", errors="replace"
        )
    except FileNotFoundError as exc:
        raise Refused(f"{args[0]} is not installed or not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise Refused(f"{' '.join(args[:3])} did not finish in {timeout:.0f} seconds") from exc


def docker_works() -> bool:
    try:
        return run(["docker", "ps"], timeout=30).returncode == 0
    except Refused:
        return False


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def venv_python() -> str:
    for rel in ("Scripts/python.exe", "bin/python"):
        path = ROOT / ".venv" / rel
        if path.exists():
            return str(path)
    return sys.executable


def state_file(ident: str) -> Path:
    return STATE_DIR / f"{ident}.json"


def read_states() -> dict[str, dict]:
    states = {}
    for path in sorted(STATE_DIR.glob("*.json")) if STATE_DIR.exists() else []:
        try:
            states[path.stem] = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            continue
    return states


def container_exists(name: str) -> bool:
    return run(["docker", "inspect", "-f", "{{.Name}}", name], timeout=30).returncode == 0


def start_container(ident: str, database: str) -> tuple[str, int]:
    """Run the container; a port taken between the check and the bind is retried."""
    name = f"plexus-seeded-{ident}"
    if container_exists(name):
        raise Refused(f"a container named {name} already exists; pick another --id")
    last = ""
    for _ in range(5):
        port = free_port()
        result = run(
            [
                "docker", "run", "-d", "--name", name, "--label", LABEL,
                "-e", f"POSTGRES_USER={USER}", "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
                "-e", f"POSTGRES_DB={database}", "--tmpfs", "/var/lib/postgresql/data",
                "-p", f"127.0.0.1:{port}:5432", IMAGE,
            ],
            timeout=600,
        )  # fmt: skip
        if result.returncode == 0:
            return name, port
        # Docker ends its error with a "Run 'docker run --help'" hint: read every line, report the error's own.
        lines = [line for line in (result.stderr or result.stdout).splitlines() if line.strip()]
        errors = [line for line in lines if not line.startswith("Run 'docker run --help'")]
        last = errors[-1].strip() if errors else "no output"
        run(["docker", "rm", "-f", name], timeout=60)  # a half-made container of this name only
        if not any(text in line for line in lines for text in PORT_TAKEN):
            break
    raise Refused(f"docker could not start {IMAGE}: {last}")


def wait_ready(name: str, database: str) -> None:
    """The image runs a temporary server (unix socket only) during first init, then
    restarts: a TCP query inside the container only answers from the final one."""
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        probe = run(
            ["docker", "exec", name, "psql", "-h", "127.0.0.1", "-U", USER, "-d", database, "-tAc", "select 1"],
            timeout=30,
        )
        if probe.returncode == 0 and probe.stdout.strip() == "1":
            return
        time.sleep(1)
    raise Refused(f"{name} did not accept connections in 90 seconds")


def admin_sql(server_url: str, sql: str) -> None:
    code = (
        "import asyncio, asyncpg, sys\n"
        "async def go():\n"
        "    c = await asyncpg.connect(sys.argv[1], timeout=15)\n"
        "    try:\n"
        "        await c.execute(sys.argv[2])\n"
        "    finally:\n"
        "        await c.close()\n"
        "asyncio.run(go())\n"
    )
    result = run([venv_python(), "-I", "-c", code, server_url, sql], timeout=60)
    if result.returncode:
        raise Refused(
            f"the server refused {sql.split()[0]} {sql.split()[1]}: {result.stderr.strip().splitlines()[-1:]}"
        )


def server_parts(server: str) -> tuple[str, str]:
    """(url of the maintenance database, url prefix without a database)."""
    parts = urlsplit(server)
    if parts.scheme not in ("postgresql", "postgres") or not parts.hostname:
        raise Refused(f"{SERVER_VARIABLE} / --pg-server must be a postgresql:// URL of a running server")
    if parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise Refused("the server must be on this computer (127.0.0.1)")
    prefix = f"{parts.scheme}://{parts.netloc}"
    return f"{prefix}/postgres", prefix


def fill(url: str) -> dict:
    env = {
        "PLEXUS_LOAD_PG_URL": url,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        # The app writes its session key where this points; keep it out of the checkout.
        "APP_SESSION_KEY_FILE": str(STATE_DIR / "load-session-key"),
    }
    result = run([venv_python(), str(ROOT / "tools" / "load_scratch.py"), *LOAD_ARGS], timeout=900, env=env)
    if result.returncode:
        raise Refused(f"the load tool failed: {(result.stderr or result.stdout).strip()[-600:]}")
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise Refused("the load tool printed no report") from exc


ROUTES_TEXT = (
    "Codes: L - local, C - connected, S - static\n"
    "S*    0.0.0.0/0 [1/0] via 192.0.2.1\n"
    "C        192.0.2.0/24 is directly connected, GigabitEthernet0/0/1\n"
    "L        192.0.2.2/32 is directly connected, GigabitEthernet0/0/1\n"
    "S        198.51.100.0/24 [1/0] via 192.0.2.254\n"
)
CONFIG_TEXT = "hostname {name}\ninterface GigabitEthernet0/0/1\n ip address 192.0.2.2 255.255.255.0\nline vty 0 4\n transport input ssh\n"
ROUTED_TYPES = ("cisco_ios", "cisco_xe")  # their captures are the IOS text below
PROFILE_NAME = "Invented baseline"
UPS = {
    "output_status": 2, "output_status_label": "Online", "battery_status": 2, "battery_status_label": "Normal",
    "battery_needs_replacing": False, "battery_capacity_pct": 100, "runtime_minutes": 42, "output_load_pct": 31,
    "input_voltage_v": 230.1, "input_frequency_hz": 50.0, "output_voltage_v": 230.0,
    "last_transfer_cause_label": "No transfer", "battery_temperature_c": 24, "model": "Invented Smart-UPS 1500",
    "firmware": "1.0", "serial": "INVUPS0001", "nmc_model": "Invented card", "nmc_firmware": "1.0",
}  # fmt: skip
NAS = {
    "system_status_label": "Normal", "system_status_class": "ok", "power_status_label": "Normal",
    "power_status_class": "ok", "system_fan_status_class": "ok", "cpu_fan_status_class": "ok",
    "thermal_status_label": "Normal", "thermal_status_class": "ok", "temperature_c": 38,
    "disks": [{"index": 1, "name": "Disk 1", "status_label": "Normal", "status_class": "ok", "temperature_c": 36}],
    "volumes": [{"index": 1, "name": "Volume 1", "status_label": "Normal", "status_class": "ok",
                 "total_bytes": 4_000_000_000_000, "used_pct": 40}],
}  # fmt: skip
VENDOR_DEVICES = (("inv-ups-1", "192.0.2.61", "apc_ups", UPS), ("inv-nas-1", "192.0.2.62", "synology_dsm", NAS))

# The stand-in device: the one seeded device that answers SSH, under ``backend``.
DEVICE = ("inv-cli-1", "192.0.2.70", "cisco_ios")
LOGIN = ("invented", "invented-login")  # of the stand-in device only
ADMIN = "admin"  # the dev admin's name (APP_ENV=dev)
# A second sign-in, for gate checks: a user whose one access group leaves `monitoring` out.
LIMITED = ("limited", "invented-limited")
LIMITED_GROUP = "Invented no monitoring"
LIMITED_FEATURES = ["dashboard", "inventory", "topology"]
# Three more, for the gates of the Monitoring page: one who reads `monitoring` and may change nothing
# (no `monitoring.write`), one who has `graph-templates` alone of the page's features, and one who may
# modify `monitoring` and is no admin (what stays admin only is refused to them).
READ_ONLY = ("readonly", "invented-readonly")
READ_ONLY_GROUP = "Invented read-only monitoring"
READ_ONLY_FEATURES = ["dashboard", "inventory", "monitoring"]
GRAPHS_ONLY = ("graphs", "invented-graphs")
GRAPHS_ONLY_GROUP = "Invented graphs only"
GRAPHS_ONLY_FEATURES = ["dashboard", "graph-templates"]
OPERATOR = ("operator", "invented-operator")
OPERATOR_GROUP = "Invented monitoring operator"
OPERATOR_FEATURES = ["dashboard", "inventory", "monitoring", "monitoring.write"]
# (sign-in, access group, the group's features, display name): each user is in its one group.
GATE_USERS = (
    (LIMITED, LIMITED_GROUP, LIMITED_FEATURES, "Invented limited user"),
    (READ_ONLY, READ_ONLY_GROUP, READ_ONLY_FEATURES, "Invented read-only user"),
    (GRAPHS_ONLY, GRAPHS_ONLY_GROUP, GRAPHS_ONLY_FEATURES, "Invented graphs user"),
    (OPERATOR, OPERATOR_GROUP, OPERATOR_FEATURES, "Invented operator"),
)

PAGE_ROWS = ["ipam", "software", "sync", "changes", "delegator", "lab"]


async def add_page_rows(host: dict, credential_id: int) -> None:
    """Rows for the IPAM, Software, Sync, Changes, Delegator and Lab pages, all invented."""
    import routes.database as db
    from routes.db import sync as sync_db

    group_id = int(host["group_id"])
    # IPAM: a source with two subnets, and a DHCP server with a scope and a lease on the first. The server is
    # off, so the app's DHCP sync never calls its invented address and never replaces these rows.
    source = await db.create_ipam_source("netbox", "Invented IPAM", "https://ipam.example.com", enabled=False)
    for subnet, text in (("198.51.100.0/24", "Invented users"), ("203.0.113.0/24", "Invented servers")):
        await db.create_ipam_prefix(int(source["id"]), subnet, text)
    await db.save_dhcp_pools("invented-dhcp", [{
        "pool_key": "invented-dhcp:users", "source": "api", "source_ref": "invented-dhcp",
        "device_name": "invented-dhcp", "pool_name": "Invented users", "subnet": "198.51.100.0/24",
        "address_range": "198.51.100.10-198.51.100.200", "size": 191, "used": 40, "free": 151,
        "utilization_pct": 21, "level": "ok",
    }])  # fmt: skip
    # That pool is the one Monitoring > Capacity lists; the IPAM page's DHCP Servers card reads this server.
    server = await db.create_dhcp_server(
        "kea", "Invented DHCP", "https://dhcp.example.com", notes="Invented", enabled=False, created_by="seed"
    )
    await db.replace_dhcp_server_snapshot(int(server["id"]), [{
        "external_id": "1", "subnet": "198.51.100.0/24", "name": "Invented users",
        "range_start": "198.51.100.10", "range_end": "198.51.100.200",
        "total_addresses": 191, "used_addresses": 40, "free_addresses": 151, "state": "active",
    }], [{
        "scope_subnet": "198.51.100.0/24", "address": "198.51.100.10", "mac_address": "02:00:5e:00:53:01",
        "hostname": "inv-client-1", "state": "active",
    }])  # fmt: skip
    # Software: the first device gets a model and version; the app's own refresh tracks it (a row written
    # straight into the tracker is removed by the app's next refresh) and matches one advisory to it.
    from netcontrol.integrations.software.versions import classify_host
    from netcontrol.routes.software import refresh_software

    await db.update_host_device_info(int(host["id"]), "Invented-48", "15.2(1)")
    platform, version = classify_host(host["device_type"], "Invented-48", "15.2(1)")
    await db.upsert_software_advisory({
        "advisory_id": "INV-2026-0001", "source": "manual", "title": "Invented advisory", "severity": "high",
        "platform": platform, "affected_versions": [version], "fixed_versions": ["15.2(2)"],
        "summary": "Invented advisory for page sweeps.",
    })  # fmt: skip
    await refresh_software(notify=False)
    # Sync: a connection and a job.
    connection = await sync_db.create_connection({
        "name": "Invented NetBox", "kind": "netbox", "base_url": "https://netbox.example.com",
        "auth_type": "token", "credential_id": credential_id,
    }, "seed")  # fmt: skip
    await sync_db.create_job({
        "name": "Invented import", "connection_id": connection["id"], "object_types": ["device"],
        "direction": "import", "description": "Invented job",
    }, "seed")  # fmt: skip
    # Changes: a risk analysis and a deployment that cites it.
    analysis_id = await db.create_risk_analysis(
        "commands", int(host["id"]), group_id, "medium", 42.0, "ntp server 192.0.2.123", created_by="seed"
    )
    await db.create_deployment(
        "Invented NTP change", group_id, credential_id, "commands", "ntp server 192.0.2.123",
        risk_analysis_id=analysis_id, host_ids=json.dumps([int(host["id"])]), description="Invented", created_by="seed",
    )  # fmt: skip
    # Delegator: a playbook and a finished job. A job left queued is started by the app's queue at startup,
    # against the invented devices.
    playbook_id = await db.create_playbook("Invented playbook", "invented.py", "Invented", content="print('x')")
    job_id = await db.create_job(playbook_id, group_id, credential_id, launched_by="seed")
    await db.finish_job(job_id, "success", hosts_ok=1)
    # Lab: an environment with a device.
    environment_id = await db.create_lab_environment("Invented lab", "Invented environment", shared=True)
    await db.create_lab_device(environment_id, "inv-lab-1", "192.0.2.50", "cisco_ios", "Invented-48")


async def add_login() -> int:
    """The invented login, owned by the dev admin and set as the default credential. A user sees
    only their own credentials, so the admin is made here when the app has not made it yet: the
    dev sign-in (admin / netcontrol) gives the account its password."""
    import routes.database as db
    from routes.crypto import encrypt

    admin = await db.get_user_by_username(ADMIN)
    if admin is None:
        await db.create_user(
            ADMIN, secrets.token_hex(32), secrets.token_hex(16),
            display_name="Administrator", role="admin", must_change_password=False,
        )  # fmt: skip
        admin = await db.get_user_by_username(ADMIN)
    credential_id = await db.create_credential("Invented login", LOGIN[0], encrypt(LOGIN[1]), owner_id=int(admin["id"]))
    stored = await db.get_auth_setting("auth_config") or {}
    await db.set_auth_setting("auth_config", {**stored, "default_credential_id": credential_id})
    return credential_id


async def add_gate_users() -> None:
    """The users of the gate checks (GATE_USERS): without `monitoring`, with read-only `monitoring`,
    with `graph-templates` alone, with modify access to `monitoring`. Every device is theirs to read
    (each group's scope is all), so what the app refuses them is refused by the feature or the role alone."""
    import routes.database as db
    from netcontrol.password_hashing import hash_password

    for (name, password), group, features, display_name in GATE_USERS:
        salt = secrets.token_hex(16)
        user_id = await db.create_user(
            name, hash_password(password, salt), salt, display_name=display_name, role="user"
        )
        group_id = await db.create_access_group(group, f"{group}: for gate checks", features)
        await db.set_user_groups(user_id, [group_id])


async def add_extras() -> dict:
    """Add the extra rows to a database the load tool filled, through the app's
    functions. The caller sets APP_DB_ENGINE and APP_DATABASE_URL first.
    Returns the host names it filled. Refuses to run twice."""
    import routes.database as db
    from netcontrol import hardware_components as hw, route_monitor

    if any(p.get("name") == PROFILE_NAME for p in await db.get_compliance_profiles()):
        raise Refused("the extras are already in this database")
    hosts = sorted(
        (
            h
            for h in await db.get_all_hosts()
            if h.get("device_type") in ROUTED_TYPES and route_monitor.read_table(ROUTES_TEXT, h["device_type"])
        ),
        key=lambda h: ("-rtr-" not in str(h["hostname"]), "-sw" not in str(h["hostname"]), str(h["hostname"])),
    )[:2]
    if len(hosts) < 2:
        raise Refused("the database holds fewer than two devices with a parsed route table; run the load tool first")
    rules = [
        {"name": "SSH only", "type": "must_contain", "pattern": "transport input ssh"},
        {"name": "No telnet", "type": "must_not_contain", "pattern": "transport input telnet"},
    ]
    profile_id = await db.create_compliance_profile(PROFILE_NAME, "Invented rules", json.dumps(rules), "medium", "seed")
    credential_id = await add_login()
    await add_gate_users()
    out = []
    assigned: dict[int, int] = {}
    for number, host in enumerate(hosts, start=1):
        host_id, name = int(host["id"]), str(host["hostname"])
        await db.create_route_snapshot(host_id, 4, ROUTES_TEXT, f"invented-{number}")
        parts = [
            ("chassis", "1", "Chassis", "Invented chassis", "INV-CHASSIS"),
            ("module", "2", "Module 2", "Invented line card", "INV-MODULE"),
            ("power_supply", "3", "Power supply 1", "Invented power supply", "INV-PSU"),
        ]
        components = [
            hw.Component(cat, slot, label, descr, model, f"INV{number}{slot}{model[-3:]}")
            for cat, slot, label, descr, model in parts
        ]
        await hw.apply_read(host_id, "snmp", components)
        old_text = CONFIG_TEXT.format(name=name)
        new_text = old_text.replace("transport input ssh", "transport input ssh telnet")
        await db.create_config_backup(None, host_id, old_text)
        await db.create_config_backup(None, host_id, new_text)
        baseline_id = await db.create_config_baseline(host_id, "Invented baseline", old_text, "manual", "seed")
        snapshot_id = await db.create_config_snapshot(host_id, new_text)
        await db.create_config_drift_event(host_id, snapshot_id, baseline_id, "+ transport input ssh telnet", 1, 0)
        group_id = host.get("group_id")
        if group_id and group_id not in assigned:  # one assignment per group
            assigned[group_id] = await db.create_compliance_assignment(
                profile_id, int(group_id), credential_id, 86400, "seed"
            )
        assignment_id = assigned.get(group_id)
        findings = [
            {"name": rules[0]["name"], "type": rules[0]["type"], "pattern": rules[0]["pattern"],
             "passed": True, "detail": "Pattern found"},
            {"name": rules[1]["name"], "type": rules[1]["type"], "pattern": rules[1]["pattern"],
             "passed": False, "detail": f"Found: {rules[1]['pattern']}"},
        ]  # fmt: skip
        await db.create_compliance_scan_result(
            assignment_id, profile_id, host_id, "non-compliant", 2, 1, 1, json.dumps(findings), new_text
        )
        out.append(name)
    # The device page picks its UPS or NAS card by the device's type, so each reading sits on a
    # device of that type, with one poll (the page reads the type from the newest poll).
    for name, ip, kind, reading in VENDOR_DEVICES:
        vendor_id = await db.add_host(int(hosts[0]["group_id"]), name, ip, kind, address_confirmed=True)
        await db.create_monitoring_poll(vendor_id, uptime_seconds=86400, response_time_ms=2.0, icmp_alive=True)
        await db.set_host_vendor_status(vendor_id, kind, reading)
    await add_page_rows(hosts[0], credential_id)
    # The stand-in device, with an alert whose show commands it answers (a CPU alert has some).
    name, ip, kind = DEVICE
    device_id = await db.add_host(int(hosts[0]["group_id"]), name, ip, kind, address_confirmed=True)
    await db.create_monitoring_alert(
        device_id, None, "threshold", "cpu", "Invented CPU 95%", severity="warning", value=95, threshold=90,
        dedup_key="invented-cpu", hostname=name, notify=False,
    )  # fmt: skip
    return {
        "hosts": out,
        "vendor_hosts": [d[0] for d in VENDOR_DEVICES],
        "pages": PAGE_ROWS,
        "device": name,
        "limited_user": LIMITED[0],
        "gate_users": [user[0][0] for user in GATE_USERS],
    }


def run_extras(url: str) -> dict:
    env = {"PLEXUS_EXTRAS_URL": url, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
           "APP_SESSION_KEY_FILE": str(STATE_DIR / "load-session-key")}  # fmt: skip
    result = run([venv_python(), str(Path(__file__).resolve()), "_extras"], timeout=300, env=env)
    if result.returncode:
        raise Refused(f"the extras step failed: {(result.stderr or result.stdout).strip()[-600:]}")
    return json.loads(result.stdout)


def _extras_child() -> int:
    import asyncio

    os.environ["APP_DB_ENGINE"] = "postgres"
    os.environ["APP_DATABASE_URL"] = os.environ["PLEXUS_EXTRAS_URL"]
    sys.path.insert(0, str(ROOT))

    async def go() -> dict:
        import routes.database as db

        try:
            return await add_extras()
        finally:
            await db.close_db_pool()

    print(json.dumps(asyncio.run(go())))
    return 0


def device_answer(line: str) -> str:
    """What the stand-in device prints for one line it is sent."""
    words = line.split()
    if not words or words[0] == "terminal":
        return ""
    if words[0] != "show":
        return "% Invalid input detected at '^' marker."
    return f"Invented answer of {DEVICE[0]} to: {' '.join(words)}\nCPU utilization for five seconds: 12%/0%; one minute: 10%"


def _device_session(client: socket.socket, key) -> None:
    """One SSH session of the stand-in device: the invented login, a shell with an IOS prompt."""
    import paramiko

    class Gate(paramiko.ServerInterface):
        def get_allowed_auths(self, username):
            return "password"

        def check_auth_password(self, username, password):
            return paramiko.AUTH_SUCCESSFUL if (username, password) == LOGIN else paramiko.AUTH_FAILED

        def check_channel_request(self, kind, chanid):
            return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

        def check_channel_pty_request(self, *args):
            return True

        def check_channel_shell_request(self, channel):
            return True

    transport = paramiko.Transport(client)
    try:
        transport.add_server_key(key)
        transport.start_server(server=Gate())
        channel = transport.accept(30)
        if channel is None:
            return
        prompt = f"{DEVICE[0]}#"
        channel.sendall(f"\r\n{prompt}".encode())
        line = ""
        while data := channel.recv(1024):
            for char in data.decode("utf-8", "replace"):
                if char == "\r":
                    continue
                if char != "\n":
                    line += char
                    channel.sendall(char.encode())  # the echo a terminal session gives
                    continue
                if line.strip() in ("exit", "logout"):
                    return
                answer = device_answer(line).replace("\n", "\r\n")
                channel.sendall(("\r\n" + (answer + "\r\n" if answer else "") + prompt).encode())
                line = ""
    except Exception as exc:  # noqa: BLE001 - one bad session must not end the device
        print(f"seeded_app: stand-in device session ended: {type(exc).__name__}", file=sys.stderr)
    finally:
        transport.close()


def serve_device(listener: socket.socket) -> None:
    """Blocking: answer SSH on ``listener`` as the stand-in device until it is closed."""
    import threading

    import paramiko

    key = paramiko.RSAKey.generate(2048)
    while True:
        try:
            client, _ = listener.accept()
        except OSError:
            return
        threading.Thread(target=_device_session, args=(client, key), daemon=True).start()


def route_to_device(port: int) -> None:
    """Send the SSH sessions this process opens to the stand-in device's address (and no other) to
    127.0.0.1:``port``. The app reads ``netmiko.ConnectHandler`` at each sign-in."""
    import netmiko

    real = netmiko.ConnectHandler

    def connect(*args, **kwargs):
        if kwargs.get("host") == DEVICE[1]:
            kwargs = {**kwargs, "host": "127.0.0.1", "port": port}
        return real(*args, **kwargs)

    netmiko.ConnectHandler = connect


def pick_sweep(ident: str | None) -> tuple[str, dict]:
    """The sweep ``ident`` names, or the only one running."""
    states = read_states()
    if not ident:
        if len(states) != 1:
            raise Refused(f"{len(states)} sweeps are running ({', '.join(states) or 'none'}); name one: <id>")
        ident = next(iter(states))
    if ident not in states:
        raise Refused(f"no sweep {ident} (see: seeded_app.py list)")
    return ident, states[ident]


def backend(args: argparse.Namespace) -> int:
    """Run the app on a sweep's database, with the stand-in device in this process."""
    import runpy
    import threading

    ident, state = pick_sweep(args.id)
    if not state.get("url"):
        raise Refused(f"sweep {ident} was never filled; stop it and start again")
    try:
        import netmiko  # noqa: F401
        import paramiko  # noqa: F401
    except ImportError as exc:
        raise Refused(f"{exc.name} is not installed in this Python; run with the repo's .venv") from exc
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    os.environ |= {"APP_DB_ENGINE": "postgres", "APP_DATABASE_URL": state["url"]}
    os.environ.setdefault("APP_ENV", "dev")
    os.environ.setdefault("APP_SECRET_KEY", secrets.token_hex(32))
    for stream in (sys.stdout, sys.stderr):  # the app's banner is not cp1252 text
        stream.reconfigure(encoding="utf-8", errors="replace")
    threading.Thread(target=serve_device, args=(listener,), daemon=True).start()
    route_to_device(port)
    print(f"seeded_app: {DEVICE[0]} ({DEVICE[1]}) answers SSH on 127.0.0.1:{port}", file=sys.stderr, flush=True)
    script = ROOT / "templates" / "run.py"
    os.chdir(ROOT)
    sys.argv = [str(script), "--port", str(args.port)]
    runpy.run_path(str(script), run_name="__main__")
    return 0


def start(args: argparse.Namespace) -> int:
    if not (ROOT / "tools" / "load_scratch.py").exists():
        raise Refused("tools/load_scratch.py is not in this checkout (it reaches main by pull request)")
    ident = args.id or secrets.token_hex(3)
    if not re.fullmatch(r"[a-z0-9]{3,16}", ident):
        raise Refused("--id must be 3 to 16 lowercase letters or digits")
    if state_file(ident).exists():
        raise Refused(f"sweep {ident} is already running; stop it first or pick another --id")
    database = f"plexus_scratch_{ident}"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    server = args.pg_server or os.environ.get(SERVER_VARIABLE, "")
    state: dict = {"id": ident, "database": database, "created": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        if not server and docker_works():
            name, port = start_container(ident, database)
            state |= {"kind": "container", "container": name, "port": port}
            state_file(ident).write_text(json.dumps(state), encoding="utf-8")  # so a failure below can clean up
            wait_ready(name, database)
            url = f"postgresql://{USER}@127.0.0.1:{port}/{database}"
        elif server:
            maintenance, prefix = server_parts(server)
            admin_sql(maintenance, f'CREATE DATABASE "{database}"')
            state |= {"kind": "database", "server": maintenance}
            state_file(ident).write_text(json.dumps(state), encoding="utf-8")
            url = f"{prefix}/{database}"
        else:
            raise Refused(
                "docker ps fails (Docker is not running) and no server was given: start Docker, or start the scratch "
                f"Postgres of the run-tests-locally skill and pass --pg-server postgresql://<user>@127.0.0.1:<port>/postgres (or set {SERVER_VARIABLE})"
            )
        report = fill(url)
        report["extras"] = run_extras(url)
        state["url"] = url
        state_file(ident).write_text(json.dumps(state), encoding="utf-8")
    except BaseException:
        if state_file(ident).exists():
            try:
                teardown(ident)
            except Refused as exc:
                print(f"seeded_app: cleanup failed: {exc}", file=sys.stderr)
        raise
    print(f"devices: {json.dumps(report.get('devices'))}")
    print(f"extras: {json.dumps(report['extras'])}")
    print(f"id: {ident}  (stop with: seeded_app.py stop {ident})")
    print(f"APP_DATABASE_URL={url}")
    print("Launch the backend with APP_DB_ENGINE=postgres APP_ENV=dev and that URL (SKILL.md, Launch step 2),")
    print(f"or, for a device that answers show commands: seeded_app.py backend --port <api> --id {ident}")
    return 0


def teardown(ident: str) -> str:
    path = state_file(ident)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"no sweep {ident} (see: seeded_app.py list)") from exc
    if state.get("kind") == "container":
        name = state["container"]
        if container_exists(name):
            labels = run(
                ["docker", "inspect", "-f", '{{index .Config.Labels "plexus-seeded-app"}}', name], timeout=30
            ).stdout.strip()
            if labels != "1":
                raise Refused(f"container {name} does not carry the seeded_app label; not removing it")
            result = run(["docker", "rm", "-f", name], timeout=120)
            if result.returncode:
                raise Refused(f"docker rm {name} failed: {result.stderr.strip()}")
        what = f"removed container {name}"
    else:
        admin_sql(state["server"], f'DROP DATABASE IF EXISTS "{state["database"]}" WITH (FORCE)')
        what = f"dropped database {state['database']}"
    path.unlink(missing_ok=True)
    return what


def stop(args: argparse.Namespace) -> int:
    ident = args.id
    if not ident:
        ident, _ = pick_sweep(None)
    print(f"{ident}: {teardown(ident)}")
    return 0


def list_sweeps(_: argparse.Namespace) -> int:
    for ident, state in read_states().items():
        print(f"{ident}\t{state.get('container') or state.get('database')}\t{state.get('url', '(not filled)')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("start", help="make and fill a scratch database")
    one.add_argument("--id", help="3-16 lowercase letters or digits (default: random)")
    one.add_argument("--pg-server", help=f"no Docker: URL of a running local server ({SERVER_VARIABLE})")
    one.set_defaults(func=start)
    two = sub.add_parser("stop", help="remove what start made")
    two.add_argument("id", nargs="?")
    two.set_defaults(func=stop)
    three = sub.add_parser("extras", help="add the extra per-device rows to a filled database (once)")
    three.add_argument("url", help="the database's postgresql:// URL")
    three.set_defaults(func=lambda a: print(json.dumps(run_extras(a.url))) or 0)
    four = sub.add_parser("backend", help="run the app on a sweep's database, with a device that answers SSH")
    four.add_argument("--port", type=int, required=True, help="the port the app listens on")
    four.add_argument("--id", help="the sweep (default: the only one running)")
    four.set_defaults(func=backend)
    sub.add_parser("_extras").set_defaults(func=lambda _: _extras_child())
    sub.add_parser("list", help="show running sweeps").set_defaults(func=list_sweeps)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Refused as exc:
        print(f"seeded_app: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("seeded_app: interrupted; what start made was removed", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
