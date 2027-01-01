"""One disposable Template Configurator worker. Only fixed status bytes and exit codes leave it."""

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
from importlib import metadata
from pathlib import Path

JOB_PATH = "/api/poller/jobs/v1"
DRIVERS = ("cisco_ios", "cisco_xe")
PROGRESS = ("connecting", "connected", "configuring", "saving", "waiting")


def _contract() -> str:
    """Compare installed code, including the driver and isolation policy, not just the protocol version."""
    root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    try:
        for path in ("templates/playbooks/template_configurator.py", "templates/playbooks/_common.py",
                     "templates/playbooks/__init__.py", "routes/runner.py", "netcontrol/job_worker.py",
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


async def available() -> bool:
    """Prove the real child can enter isolation and load exactly the advertised task before claiming."""
    if not CONTRACT or not _profile():
        return False
    try:
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "netcontrol.job_worker", "--check", CONTRACT,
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

    The only socket was already connected to the approved numeric address and
    port. Install this before creating threads so they inherit the restriction.
    """
    libc = ctypes.CDLL(None)
    fs = (1 << 1) | sum(1 << bit for bit in range(4, 15))
    rules = (ctypes.c_uint64 * 2)(fs, 3)
    fd = libc.syscall(444, ctypes.byref(rules), ctypes.sizeof(rules), 0)
    if fd < 0 or libc.prctl(38, 1, 0, 0, 0) or libc.syscall(446, fd, 0):
        raise RuntimeError("Worker isolation unavailable")
    os.close(fd)


def _connector(target: dict, sock: socket.socket, deadline: list[float]):
    from netmiko.cisco.cisco_ios import CiscoIosSSH

    class Pin:
        def missing_host_key(self, client, hostname, key):
            actual = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
            if not secrets.compare_digest("SHA256:" + actual, target["fingerprint"]):
                raise ConnectionError("Device identity changed")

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


async def execute(payload: dict, sock: socket.socket, deadline: list[float], report=None) -> bool | None:
    """None means an error after the first possible write, including loss during save."""
    target = payload["target"]
    runner = _installed_task()
    if not runner or payload["contract"] != CONTRACT or target["device_type"] not in DRIVERS:
        return False
    task = runner()
    task.inputs = task.parameters = {"relaxed_matching": payload["relaxed_matching"]}
    possible_write = False

    def progress(code: str) -> None:
        nonlocal possible_write
        possible_write |= code in ("configuring", "saving")
        if report:
            report(code)

    progress("connecting")
    login = dict(payload["login"], _pinned_connector=_connector(target, sock, deadline), _job_progress=progress)
    # Consume events only here. Even exception text and split command echoes
    # cannot enter the supervisor, a resend buffer, logs or job history.
    failed = False
    async for event in task.run([target], login, payload["commands"], payload["dry_run"]):
        failed |= event.level == "error"
    return None if failed and possible_write else not failed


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
    if sys.argv[1:] == ["--check", CONTRACT]:
        _restrict()
        from netmiko.cisco.cisco_ios import CiscoIosSSH  # noqa: F401

        return 0 if _installed_task() else 2
    payload = json.loads(sys.stdin.buffer.readline())
    deadline = [float(payload.pop("deadline"))]
    target = payload["target"]
    if time.monotonic() >= deadline[0] or payload["contract"] != CONTRACT:
        return 2
    try:
        sock = socket.create_connection((target["ip_address"], target["port"]), timeout=10)
    except OSError:
        return 1
    with sock:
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
        def report(code: str) -> None:
            os.write(1, bytes([PROGRESS.index(code)]))

        result = asyncio.run(execute(payload, sock, deadline, report))
        return 2 if result is None else 0 if result else 1


if __name__ == "__main__":
    try:
        result = _main()
    except Exception:
        result = 2
    os._exit(result)
