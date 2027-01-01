"""Single-device Ansible adapter for the paired job channel. No in-process fallback."""

import asyncio
import json
import socket

import yaml
from routes.secret_resolver import LineScrubber

from netcontrol.ansible_environments import EnvironmentPins, builtin_pins, check_environment, spec_digest
from netcontrol.job_worker import masking_values, verify_key
from netcontrol.yaml_safe import safe_load_no_alias

_COMMAND = "cisco.ios.ios_command"
_CONFIG = "cisco.ios.ios_config"
_DEBUG = "ansible.builtin.debug"
_PAUSE = "ansible.builtin.pause"


def _literal(value) -> bool:
    return (isinstance(value, str) and value.isprintable() and 0 < len(value) <= 1024
            and not any(marker in value for marker in ("{{", "{%", "{#")))


def _supported(task: dict) -> bool:
    if "name" in task and not _literal(task["name"]):
        return False
    actions = set(task) - {"name"}
    if len(actions) != 1:
        return False
    action = actions.pop()
    args = task[action]
    if not isinstance(args, dict) or len(args) != 1:
        return False
    if action == _DEBUG:
        return _literal(args.get("msg"))
    if action == _PAUSE:
        return type(args.get("seconds")) is int and 1 <= args["seconds"] <= 600
    if action not in (_COMMAND, _CONFIG):
        return False
    lines = args.get("commands" if action == _COMMAND else "lines")
    return (isinstance(lines, list) and 0 < len(lines) <= 1000 and all(_literal(line) for line in lines)
            and (action != _COMMAND or all(line.lower().startswith("show ") for line in lines)))


def device_tasks(content: str) -> list[dict]:
    """Rebuild a literal play for one host. Never pass through YAML tags, delegates,
    connection overrides, lookups, task control or arbitrary controller code.
    """
    if len(content.encode()) > 65536:
        raise ValueError
    try:
        plays = safe_load_no_alias(content)
    except (yaml.YAMLError, RecursionError, OverflowError) as exc:
        raise ValueError from exc
    if not isinstance(plays, list) or len(plays) != 1 or not isinstance(plays[0], dict):
        raise ValueError
    play = plays[0]
    if (set(play) - {"name", "hosts", "gather_facts", "tasks"}
            or play.get("hosts") not in ("all", "plexus_targets")
            or play.get("gather_facts", False) is not False):
        raise ValueError
    return _validated_tasks(play.get("tasks"))


def _validated_tasks(tasks) -> list[dict]:
    if not isinstance(tasks, list) or not 0 < len(tasks) <= 256:
        raise ValueError
    remaining = 65536
    for task in tasks:
        if not isinstance(task, dict) or not _supported(task):
            raise ValueError
        remaining -= len(json.dumps(task).encode())
        if remaining < 0:
            raise ValueError
    return tasks


def needs_ssh(tasks: list[dict]) -> bool:
    return any(_COMMAND in task or _CONFIG in task for task in tasks)


async def prepare(selection: dict) -> dict | str:
    """Probe the site's own approved image before asking central for any credentials."""
    try:
        async with asyncio.timeout(15):
            pins = EnvironmentPins.model_validate(selection["pins"]).model_dump()
            digest = spec_digest(pins)
            if digest != selection["digest"] or (not selection["id"] and pins != builtin_pins()):
                return "environment_mismatch"
            check = await check_environment(selection["id"], pins, for_run=True)
            if not check.get("ok"):
                if "ansible_core" in check:
                    return "environment_mismatch"
                return "environment_missing" if check.get("missing") else "runner_unavailable"
            if selection.get("device") and (not check.get("device_relay") or not hasattr(socket, "send_fds")):
                return "relay_unavailable"
            # Docker image IDs are local to a site. Only use the ID just checked
            # here, and require the broker to compare it again at launch.
            environment = {"id": 0, "version": selection["version"], "expected_image": check["image"]}
            if pins != builtin_pins():
                environment.update(id=selection["id"], digest=digest)
            return environment
    except (KeyError, ValueError, OSError, TimeoutError, ImportError):
        return "runner_unavailable"


def _known_host(target: dict, sock: socket.socket) -> str:
    """Obtain the public key without authentication; pin it in the actual SSH client too."""
    from paramiko import Transport

    with Transport(sock) as transport:
        transport.start_client(timeout=10)
        key = transport.get_remote_server_key()
        verify_key(target, key)
        return f"127.0.0.1,[127.0.0.1]:2222 {key.get_name()} {key.get_base64()}"


async def run(payload: dict, emit, sock: socket.socket | None = None, device: socket.socket | None = None) -> int:
    """In the disposable worker. Only fixed progress goes back, never module output."""
    from routes.ansible_runner_backend import _execute_isolated

    target = payload["target"]
    tasks = list(_validated_tasks(payload["playbook"]))
    login = payload["login"]
    scrubber = LineScrubber(masking_values(payload))
    if needs_ssh(tasks):
        if sock is None or device is None:
            return 1
        try:
            key = await asyncio.to_thread(_known_host, target, sock)
        except Exception:
            return 1
        # Only the fixed setup steps run locally. No password is sent by the
        # probe. Paramiko checks this key again on every network_cli connection.
        local = {"delegate_to": "localhost", "check_mode": False, "become": False}
        tasks[:0] = [
            {**local, "name": "Prepare SSH directory",
             "ansible.builtin.file": {"path": "~/.ssh", "state": "directory", "mode": "0700"}},
            {**local, "name": "Install verified device key",
             "ansible.builtin.known_hosts": {"name": "127.0.0.1", "key": key, "state": "present"}},
        ]
    else:
        device = None
    # Use fixed names for configuration steps so neither playbook labels nor
    # module output determine whether an unsuccessful live run is safe to retry.
    for index, task in enumerate(tasks):
        tasks[index] = {**task, "name": f"Device step {index}"}
    writes = {task["name"] for task in tasks if _CONFIG in task and not payload["dry_run"]}
    possible_write = False
    play = [{"hosts": "plexus_targets", "gather_facts": False, "tasks": tasks}]
    variables = {"ansible_host": "127.0.0.1", "ansible_port": 2222, "ansible_network_cli_ssh_type": "paramiko",
                 "ansible_host_key_checking": True, "ansible_paramiko_host_key_checking": True,
                 "ansible_host_key_auto_add": False, "ansible_paramiko_host_key_auto_add": False}
    if device is None:
        # Controller-only actions must not start a persistent SSH connection
        # or put the device password in the run inventory.
        variables["ansible_connection"] = "local"
        login = {"username": "", "password": ""}

    def started(name):
        nonlocal possible_write
        possible_write |= name in writes

    async def report(event):
        if event.message.startswith("TASK ["):
            for frame in scrubber.stage("ansible_task"):
                emit(frame)
        elif event.level == "success" and event.message.startswith(("OK:", "CHANGED:")):
            for frame in scrubber.stage("ansible_ok"):
                emit(frame)

    result = await _execute_isolated(
        json.dumps(play), [dict(target, hostname="device")], login, "plexus_targets",
        payload["dry_run"], variables, report, payload["runner"], payload["job_id"], pinned=True, device_socket=device,
        task_started=started,
    )
    if result.end_reason == "not_started":
        return 3
    if result.end_reason:
        return 2
    if result.status == "success" and result.hosts_ok == 1:
        return 0
    return 2 if possible_write else 1
