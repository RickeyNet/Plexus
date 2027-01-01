"""One disposable device worker. Mask output before it enters the pipe."""

import asyncio
import base64
import ctypes
import hashlib
import json
import logging
import os
import platform
import secrets
import signal
import socket
import sys
import time
from contextlib import ExitStack
from importlib import metadata
from pathlib import Path

from routes.secret_resolver import MIN_REDACT_LENGTH, LineScrubber, OutputFrame

JOB_PATH = "/api/poller/jobs/v1"
DRIVERS = ("cisco_ios", "cisco_xe")
PROGRESS = ("connecting", "connected", "configuring", "saving", "waiting", "ansible_task", "ansible_ok")
LINE_LIMIT = 1024
EVENT_LIMIT = 4096


def _contract() -> str:
    """Compare installed code, including the driver and isolation policy, not just the protocol version."""
    root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    try:
        for path in ("templates/playbooks/template_configurator.py", "templates/playbooks/_common.py",
                     "templates/playbooks/__init__.py", "routes/runner.py", "routes/secret_resolver.py",
                     "netcontrol/job_worker.py", "netcontrol/job_channel.py",
                     "netcontrol/job_ansible.py", "netcontrol/yaml_safe.py", "netcontrol/ansible_environments.py",
                     "netcontrol/ansible_isolation.py", "netcontrol/ansible_stream.py",
                     "netcontrol/ansible_device_types.py", "routes/ansible_runner_backend.py",
                     "netcontrol/drivers/base.py", "netcontrol/drivers/cisco_ios.py", "netcontrol/drivers/cisco_xe.py"):
            digest.update((root / path).read_bytes().replace(b"\r\n", b"\n"))
        for package in ("netmiko", "paramiko"):
            digest.update(metadata.version(package).encode())
    except (OSError, metadata.PackageNotFoundError):
        return ""
    return "jobs-v1:" + digest.hexdigest()


CONTRACT = _contract()


def _profile() -> bool:
    if sys.platform != "linux" or os.geteuid() == 0 or platform.machine() not in ("x86_64", "aarch64"):
        return False
    try:
        return (len(Path("/proc/swaps").read_text().splitlines()) == 1
                and ctypes.CDLL(None).syscall(444, 0, 0, 1) >= 4)
    except OSError:
        return False


async def available(*, ansible: bool = False) -> bool:
    """Prove the real child can enter isolation and load exactly the advertised task before claiming."""
    if not CONTRACT or not _profile():
        return False
    try:
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "netcontrol.job_worker", "--check-ansible" if ansible else "--check", CONTRACT,
            env={}, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
        try:
            return await asyncio.wait_for(child.wait(), 10) == 0
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
    except (OSError, TimeoutError):
        return False


def _installed_task():
    from routes.runner import get_playbook_class
    from templates.playbooks._common import NETMIKO_AVAILABLE

    from netcontrol.drivers import get_driver

    runner = get_playbook_class("template_configurator.py")
    if (not NETMIKO_AVAILABLE or not runner or runner.__module__ != "templates.playbooks.template_configurator"
            or not sys.modules[runner.__module__].NETMIKO_AVAILABLE
            or any(type(get_driver(d)).__module__ != f"netcontrol.drivers.{d}" for d in DRIVERS)):
        return None
    return runner


def _restrict() -> None:
    """Landlock ABI 4: no filesystem mutations and no new TCP connections.

    The device sockets were already connected to the approved numeric address
    and port. Install this before creating threads so they inherit the restriction.
    """
    libc = ctypes.CDLL(None)
    fs = (1 << 1) | sum(1 << bit for bit in range(4, 15))
    rules = (ctypes.c_uint64 * 2)(fs, 3)
    fd = libc.syscall(444, ctypes.byref(rules), ctypes.sizeof(rules), 0)
    if fd < 0 or libc.prctl(38, 1, 0, 0, 0) or libc.syscall(446, fd, 0):
        raise RuntimeError("Worker isolation unavailable")
    os.close(fd)


def verify_key(target: dict, key) -> None:
    actual = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
    if not secrets.compare_digest("SHA256:" + actual, target["fingerprint"]):
        raise ConnectionError("Device identity changed")


def _connector(target: dict, sock: socket.socket, deadline: list[float]):
    from netmiko.cisco.cisco_ios import CiscoIosSSH

    class Pin:
        def missing_host_key(self, client, hostname, key):
            verify_key(target, key)

    class PinnedIOS(CiscoIosSSH):
        def _build_ssh_client(self):
            client = super()._build_ssh_client()
            client.set_missing_host_key_policy(Pin())
            return client

        def write_channel(self, out_data):
            if time.monotonic() >= deadline[0]:
                raise TimeoutError
            return super().write_channel(out_data)

        def send_config_set(self, *args, **kwargs):
            kwargs["error_pattern"] = r"(?im)^%\s*(?:invalid|incomplete|ambiguous|error|authorization failed)"
            return super().send_config_set(*args, **kwargs)

    def connect(**kwargs):
        return PinnedIOS(**kwargs, sock=sock, port=target["port"], ssh_strict=True,
                         allow_agent=False, use_keys=False, system_host_keys=False, alt_host_keys=False)

    return connect


def masking_values(payload: dict) -> set[str]:
    """Only this device's login and the exact substitutions in its commands."""
    values = {v for v in (*payload["login"].values(), *payload.get("mask", ())) if v}
    # Line framing strips separators, including those inside multi-line values.
    values |= {"".join(v.splitlines()) for v in values}
    if any(len(v) < MIN_REDACT_LENGTH for v in values):
        raise ValueError("Job secrets too short to mask")
    return values


def _write_frame(frame: str | dict) -> None:
    data = (json.dumps(frame) + "\n").encode()
    while data:
        data = data[os.write(1, data):]


async def execute(payload: dict, sock: socket.socket, deadline: list[float], report=None, output=None) -> bool | None:
    """None means an error after the first possible write, including loss during save."""
    target = payload["target"]
    runner = _installed_task()
    if not runner or payload["contract"] != CONTRACT or target["device_type"] not in DRIVERS:
        return False
    task = runner()
    task.inputs = task.parameters = {"relaxed_matching": payload["relaxed_matching"]}
    possible_write = False
    scrubber = LineScrubber(masking_values(payload))

    def emit(frames: list[OutputFrame]) -> None:
        for frame in frames:
            if isinstance(frame, str):
                if report:
                    report(frame)
            elif output:
                level, message = frame
                output({"level": level, "message": message} if len(message) <= LINE_LIMIT else "gap")

    def progress(code: str) -> None:
        nonlocal possible_write
        possible_write |= code in ("configuring", "saving")
        emit(scrubber.stage(code))

    progress("connecting")
    login = dict(payload["login"], _pinned_connector=_connector(target, sock, deadline), _job_progress=progress)
    failed = False
    async for event in task.run([target], login, payload["commands"], payload["dry_run"]):
        failed |= event.level == "error"
        # Exception details, command previews and arbitrary device transcripts
        # may contain transformed secrets. Report only the fixed stage for them.
        if (event.level not in ("info", "success", "warn", "sep")
                or event.message.startswith(("  ", "[DRY-RUN] Would apply", "Device output:", "Could not pin ",
                                             "The device answered '", "Traceback"))
                or "\x00" in event.message):
            emit(scrubber.finish(complete=False, gap=True))
            continue
        for line in event.message.splitlines():
            emit(scrubber.line(event.level, line))
    emit(scrubber.finish(complete=not failed))
    return None if failed and possible_write else not failed


async def run_site(payload: dict, sock: socket.socket | None = None, device: socket.socket | None = None) -> int:
    """Run after worker admission. Only explicit worker codes attest to a stopped run."""
    from netcontrol import job_ansible
    from netcontrol.ansible_isolation import StopConfirmed

    task = asyncio.current_task()
    if task is None:
        return 2
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        return 10 + await job_ansible.run(payload, _write_frame, sock, device)
    except StopConfirmed:
        return 14
    except asyncio.CancelledError:
        return 2


def _main() -> int:
    if sys.platform != "linux":
        return 2
    import resource
    import threading

    logging.disable(logging.CRITICAL)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None)
    if libc.prctl(4, 0, 0, 0, 0) or libc.prctl(1, signal.SIGKILL, 0, 0, 0) or not CONTRACT or not _profile():
        return 2
    if sys.argv[1:] == ["--check-ansible", CONTRACT]:
        _restrict()
        from routes.ansible_runner_backend import _execute_isolated  # noqa: F401

        from netcontrol import job_ansible  # noqa: F401

        return 0
    if sys.argv[1:] == ["--check", CONTRACT]:
        _restrict()
        from netmiko.cisco.cisco_ios import CiscoIosSSH  # noqa: F401

        return 0 if _installed_task() else 2
    payload = json.loads(sys.stdin.buffer.readline())
    deadline = [float(payload.pop("deadline"))]
    target = payload["target"]
    if time.monotonic() >= deadline[0] or payload["contract"] != CONTRACT:
        return 2
    with ExitStack() as stack:
        ansible = "playbook" in payload
        if ansible:
            from netcontrol import job_ansible

        sock = device = None
        if not ansible or job_ansible.needs_ssh(payload["playbook"]):
            try:
                endpoint = (target["ip_address"], target["port"])
                sock = stack.enter_context(socket.create_connection(endpoint, timeout=10))
                if ansible:
                    # The key probe consumes the first SSH handshake. Only the
                    # second connected socket can reach the isolated container.
                    device = stack.enter_context(socket.create_connection(endpoint, timeout=10))
            except OSError:
                return 11 if ansible else 1
        _restrict()

        def watchdog():
            import select
            while True:
                remaining = deadline[0] - time.monotonic()
                if remaining <= 0 or not select.select([sys.stdin], [], [], remaining)[0]:
                    os._exit(2)
                line = sys.stdin.buffer.readline()
                if not line:
                    os._exit(2)
                deadline[0] = float(line)

        threading.Thread(target=watchdog, daemon=True).start()
        if ansible:
            return asyncio.run(run_site(payload, sock, device))
        if sock is None:
            return 2
        result = asyncio.run(execute(payload, sock, deadline, _write_frame, _write_frame))
        return 2 if result is None else 0 if result else 1


if __name__ == "__main__":
    try:
        result = _main()
    except Exception:
        result = 2
    os._exit(result)
