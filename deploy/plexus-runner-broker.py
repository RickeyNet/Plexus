#!/usr/bin/env python3
"""Plexus runner service: starts one container per Ansible run.

Runs on the host (systemd unit ``plexus-runner-broker.service``, installed by
``deploy/bootstrap.sh``), with the host's ``python3`` and the standard library
only. The Plexus server never gets the Docker socket: it holds this service's
unix socket and can ask for status, a fixed image check or a playbook run.
This service decides the image, every Docker flag, the limits and the
network. Nothing from a request reaches a shell or a Docker flag.

One connection carries one request. The first line is a JSON header (at most
64 KiB): ``hello``, ``check``, ``run`` or ``run_checked``. A run's header is followed by the payload
(``payload_bytes`` bytes: the stream the ``ansible-runner worker`` in the
container reads on its standard input). The answer comes in frames (one kind
byte, a four-byte length, the payload): ``O`` frames carry the worker's
output, unread; ``B`` frames carry this service's own JSON messages
(``hello``, ``started``, ``refused``, ``ended``). The server may send the line
``cancel``. Closing the connection stops the run. If Docker is unavailable,
the service keeps retrying cleanup until Docker responds.

No secret and no playbook is written to disk or to the journal here. The
journal gets run names and outcomes.

Design: docs/superpowers/specs/2026-12-30-ansible-environments-design.md.
The framing is also in netcontrol/ansible_stream.py; change both together.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import select
import signal
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time

BROKER_VERSION = "1"
PROTOCOL_VERSION = 1
# The ansible-runner minor version the server speaks to; an image says its
# own in the label ``plexus.ansible-runner``.
RUNNER_MINOR = "2.4"
BUILTIN_ENVIRONMENT_ID = 0

MAX_HEADER_BYTES = 64 * 1024
MAX_PAYLOAD_BYTES = 64 * 1024 * 1024
OUTPUT_CHUNK_BYTES = 64 * 1024
KEEPALIVE_SECONDS = 30
CANCEL_GRACE_SECONDS = 5
LIMIT_GRACE_SECONDS = 10
DOCKER_TIMEOUT_SECONDS = 60
RUN_USER = "1000:1000"

FRAME_OUTPUT = b"O"
FRAME_BROKER = b"B"
_FRAME_HEAD = struct.Struct(">cI")

# Setting name -> (default, smallest, largest). Whole numbers only.
_NUMBER_SETTINGS = {
    "socket_gid": (1000, 0, 2**31 - 1),
    "max_runs": (8, 1, 256),
    "default_memory_mb": (1024, 64, 1024 * 1024),
    "max_memory_mb": (2048, 64, 1024 * 1024),
    "tmpfs_mb": (256, 16, 64 * 1024),
    "pids": (512, 32, 65536),
    "cpus": (2, 1, 1024),
    "default_time_seconds": (3600, 1, 30 * 24 * 3600),
    "max_time_seconds": (24 * 3600, 1, 30 * 24 * 3600),
    "max_output_mb": (256, 1, 64 * 1024),
}
_DEFAULT_IMAGE = "plexus-environment/builtin:local"
_IMAGE_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/:@-")
_SUBNET_CHARS = set("0123456789abcdefABCDEF.:/")

# This command never takes arguments or standard input from the app. Run
# both CLIs inside the image; the server treats the JSON as untrusted data.
_CHECK = r"""
import importlib.metadata as metadata
import json, re, subprocess
from pathlib import Path
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

issues = {"missing": set(), "incompatible": set(), "unreadable": set()}

def validate(name, spec, installed):
    if name not in installed:
        issues["missing"].add(name)
    elif not spec.contains(installed[name], prereleases=True):
        issues["incompatible"].add(name)

version = subprocess.check_output(["ansible", "--version"], text=True)
core = re.search(r"\[core ([^\]]+)\]", version).group(1)
listing = json.loads(subprocess.check_output(
    ["ansible-galaxy", "collection", "list", "--format", "json"]
))
collections = []
installed = {}
manifests = {}
for path, entries in listing.items():
    base = Path(path)
    if base.name != "ansible_collections":
        base = base / "ansible_collections"
    for name, entry in entries.items():
        if name == "ansible.builtin":
            continue
        collections.append(name + "==" + entry["version"])
        installed[name] = entry["version"]
        if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", name):
            raise ValueError("Invalid collection name")
        manifests[name] = base.joinpath(*name.split("."), "MANIFEST.json")

for name, manifest in manifests.items():
    try:
        info = json.loads(manifest.read_text(encoding="utf-8"))["collection_info"]
        for dep, constraint in info["dependencies"].items():
            spec = "" if constraint.strip() in ("", "*") else constraint
            validate(dep, SpecifierSet(spec), installed)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        issues["unreadable"].add(name)

# The runner image intentionally has no pip. Evaluate Requires-Dist in
# this interpreter so platform markers and requested extras apply here.
packages = []
distributions = {}
for dist in metadata.distributions():
    name = canonicalize_name(dist.metadata["Name"])
    packages.append(name + "==" + dist.version)
    distributions[name] = dist
versions = {name: dist.version for name, dist in distributions.items()}
pending = [(name, "") for name in distributions]
seen = set()
while pending:
    name, extra = pending.pop()
    if (name, extra) in seen:
        continue
    seen.add((name, extra))
    try:
        for text in distributions[name].requires or ():
            requirement = Requirement(text)
            if requirement.marker and not requirement.marker.evaluate({"extra": extra}):
                continue
            dep = canonicalize_name(requirement.name)
            validate(dep, requirement.specifier, versions)
            if dep in distributions:
                pending.extend((dep, requested) for requested in requirement.extras)
    except (ValueError, KeyError, TypeError):
        issues["unreadable"].add(name)

print(json.dumps({"ansible_core": core, "collections": collections, "packages": packages,
                  "dependencies": {kind: sorted(names) for kind, names in issues.items()}}))
"""


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def read_settings(path: str | None) -> dict:
    """The service's settings: ``name = value`` lines of ``path``; a missing
    file or line means the default. A value out of range is an error, never
    a silent default: a limit must not go missing."""
    settings: dict = {name: spec[0] for name, spec in _NUMBER_SETTINGS.items()}
    settings["image"] = _DEFAULT_IMAGE
    settings["runs_subnet"] = ""
    if not path or not os.path.exists(path):
        return settings
    with open(path, encoding="utf-8") as handle:
        for number, raw in enumerate(handle, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            name, found, value = line.partition("=")
            name, value = name.strip(), value.strip()
            if not found:
                raise ValueError(f"{path} line {number}: expected name = value")
            if name in _NUMBER_SETTINGS:
                _, low, high = _NUMBER_SETTINGS[name]
                if not value.isdigit() or not low <= int(value) <= high:
                    raise ValueError(f"{path} line {number}: {name} must be a whole number from {low} to {high}")
                settings[name] = int(value)
            elif name == "image":
                if not value or not set(value) <= _IMAGE_CHARS or value.startswith("-"):
                    raise ValueError(f"{path} line {number}: image is not an image reference")
                settings[name] = value
            elif re.fullmatch(r"(?:check|run)_image\.[0-9a-f]{64}", name):
                if not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
                    raise ValueError(f"{path} line {number}: environments require an immutable image id")
                settings[name] = value
            elif name == "runs_subnet":
                if not set(value) <= _SUBNET_CHARS:
                    raise ValueError(f"{path} line {number}: runs_subnet is not a network")
                settings[name] = value
            else:
                raise ValueError(f"{path} line {number}: unknown setting {name}")
    return settings


def approved_image(settings: dict, digest: str, *, check: bool = False) -> str | None:
    """Explicit host policy wins, including a check-only restriction. Signed
    imports publish one root-owned id atomically, without restarting live runs."""
    if not re.fullmatch("[0-9a-f]{64}", digest):
        return None
    image = settings.get(f"run_image.{digest}")
    probe = settings.get(f"check_image.{digest}")
    if image or probe:
        return image or (probe if check else None)
    if not settings.get("imports"):
        return None
    try:
        with open(os.path.join(settings["imports"], digest), "rb") as entry:
            info = os.fstat(entry.fileno())
            if info.st_uid != 0 or info.st_mode & 0o022:
                return None
            value = entry.read(73)
    except OSError:
        return None
    return value.strip().decode("ascii") if re.fullmatch(rb"sha256:[0-9a-f]{64}\n?", value) else None


def _whole(value: object, low: int, high: int) -> int | None:
    """``value`` when it is a whole number from ``low`` to ``high``."""
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


class Run:
    """One run's container and the reason it was told to stop, if it was."""

    def __init__(self, broker: Broker, name: str):
        self.broker = broker
        self.name = name
        self.lock = threading.Lock()
        self.reason = ""
        self.proc: subprocess.Popen | None = None
        self.done = threading.Event()

    def stop(self, reason: str, grace: int) -> None:
        """Stop the container, once. The first reason given is the one the
        server is told. Safe before the container exists: the stop is tried
        until the ``docker run`` client has ended."""
        with self.lock:
            if self.reason:
                return
            self.reason = reason
            started = self.proc is not None
        if started:
            threading.Thread(target=self._stop_container, args=(grace,), daemon=True).start()

    def _stop_container(self, grace: int) -> None:
        proc = self.proc
        if proc is None:
            return
        give_up = time.monotonic() + grace + 30
        while proc.poll() is None:
            if time.monotonic() > give_up:
                self.broker.docker("kill", self.name)
                proc.kill()
                return
            self.broker.docker("stop", "-t", str(grace), self.name, timeout=grace + 20)
            if proc.poll() is None:
                time.sleep(0.3)


class Broker:
    def __init__(self, settings: dict, docker: str, install_id: str):
        self.settings = settings
        self.docker_program = docker
        self.install_id = install_id
        self.network = f"plexus-runs-{install_id}"
        self._slots = threading.Lock()
        self._runs: set[Run] = set()
        self._network_lock = threading.Lock()
        self.stopping = threading.Event()

    # ── Docker, always with an argument list ────────────────────────────────

    def docker(self, *args: str, timeout: int = DOCKER_TIMEOUT_SECONDS) -> tuple[int, str]:
        """Run the Docker client. Returns its exit code and standard output;
        126 when it could not be run or did not answer in time."""
        try:
            done = subprocess.run(
                [self.docker_program, *args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return 126, ""
        return done.returncode, done.stdout.decode("utf-8", "replace").strip()

    def sweep(self) -> bool:
        """Remove every run container of this install: a run never outlives
        the service that relays it."""
        code, listed = self.docker(
            "ps", "-aq", "--filter", f"label=plexus.install={self.install_id}", "--filter", "label=plexus.run"
        )
        if code != 0:
            log("Docker did not list leftover runs; cannot complete cleanup")
            return False
        ids = listed.split()
        if ids:
            if self.docker("rm", "-f", "-v", *ids)[0] != 0:
                log("Docker did not remove all leftover runs")
                return False
            log(f"removed {len(ids)} run container(s) left behind")
        return True

    def builtin(self) -> tuple[dict | None, str]:
        """The Built-in environment as this host can run it, or why not."""
        ref = self.settings["image"]
        template = '{{.Id}}|{{index .Config.Labels "plexus.ansible-runner"}}|{{index .Config.Labels "plexus.environment.version"}}'
        code, out = self.docker("image", "inspect", "--format", template, ref)
        if code == 126:
            return None, "Docker does not answer on this server"
        parts = out.split("|")
        if code != 0 or len(parts) != 3 or not re.fullmatch("sha256:[0-9a-f]{64}", parts[0]):
            return None, f"the Built-in environment image ({ref}) is not on this server"
        if parts[1] != RUNNER_MINOR:
            return None, f"the Built-in environment image ({ref}) does not carry ansible-runner {RUNNER_MINOR}"
        return {
            "id": BUILTIN_ENVIRONMENT_ID,
            "name": "Built-in",
            "version": parts[2] or "local",
            "image": parts[0],
            # Off the Plexus network and apart from other runs; not yet
            # limited to the job's devices.
            "network": "open",
        }, ""

    def ensure_network(self) -> bool:
        """The run network: a bridge of its own, never the Plexus one, with
        container-to-container traffic turned off."""
        with self._network_lock:
            template = '{{.Driver}}|{{index .Labels "plexus.install"}}|{{index .Options "com.docker.network.bridge.enable_icc"}}'
            code, found = self.docker("network", "inspect", "--format", template, self.network)
            if code == 0:
                return found == f"bridge|{self.install_id}|false"
            args = [
                "network",
                "create",
                "--driver",
                "bridge",
                "--opt",
                "com.docker.network.bridge.enable_icc=false",
                "--label",
                f"plexus.install={self.install_id}",
            ]
            if self.settings["runs_subnet"]:
                args += ["--subnet", self.settings["runs_subnet"]]
            return self.docker(*args, self.network)[0] == 0

    def limits(self, asked: object) -> dict:
        """The limits of a run: what the request asks for, else the default,
        never above the host's maximum."""
        asked = asked if isinstance(asked, dict) else {}
        settings = self.settings
        memory = _whole(asked.get("memory_mb"), 64, 2**31) or settings["default_memory_mb"]
        seconds = _whole(asked.get("time_seconds"), 1, 2**31) or settings["default_time_seconds"]
        return {
            "memory_mb": min(memory, settings["max_memory_mb"]),
            "time_seconds": min(seconds, settings["max_time_seconds"]),
            "tmpfs_mb": settings["tmpfs_mb"],
            "pids": settings["pids"],
            "cpus": settings["cpus"],
            "output_mb": settings["max_output_mb"],
        }

    def run_command(self, name: str, job_id: int, image: str, limits: dict, *, check: bool = False) -> list[str]:
        """The one way a run container is started. Fixed here: no flag, mount,
        variable or image comes from a request."""
        folder_mb = max(8, limits["tmpfs_mb"] // 2)
        owner = "uid=1000,gid=1000,mode=0700"
        command = [
            self.docker_program,
            "run",
            "-i",
            "--init",
            "--pull",
            "never",
            "--name",
            name,
            "--label",
            f"plexus.run={job_id}",
            "--label",
            f"plexus.install={self.install_id}",
            "--user",
            RUN_USER,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--tmpfs",
            f"/runner:rw,noexec,nosuid,size={folder_mb}m,{owner}",
            "--tmpfs",
            f"/tmp:rw,nosuid,size={folder_mb}m,{owner}",
            "--memory",
            f"{limits['memory_mb']}m",
            "--memory-swap",
            f"{limits['memory_mb']}m",
            "--pids-limit",
            str(limits["pids"]),
            "--cpus",
            str(limits["cpus"]),
            "--network",
            "none" if check else self.network,
            # The output can hold a secret before the server has masked it:
            # Docker must not write it to the host's disk.
            "--log-driver",
            "none",
            "--entrypoint",
        ]
        if check:
            return command + ["python", image, "-I", "-c", _CHECK]
        return command + [
            "ansible-runner",
            image,
            "worker",
            "--private-data-dir",
            "/runner",
            "--keepalive-seconds",
            str(KEEPALIVE_SECONDS),
        ]

    # ── Runs ────────────────────────────────────────────────────────────────

    def claim(self, run: Run) -> bool:
        with self._slots:
            if self.stopping.is_set() or len(self._runs) >= self.settings["max_runs"]:
                return False
            self._runs.add(run)
            return True

    def release(self, run: Run) -> None:
        with self._slots:
            self._runs.discard(run)
        run.done.set()

    def retry_cleanup(self, run: Run) -> None:
        """Keep the slot, not the request or payload, until cleanup succeeds.

        A disconnected client can leave a live container behind. Never sweep
        the whole installation here: other runs may still be in progress.
        """
        delay = 1
        while not self.stopping.is_set():
            code, container = self.docker(
                "ps", "-aq", "--no-trunc",
                "--filter", f"label=plexus.install={self.install_id}",
                "--filter", "label=plexus.run",
                "--filter", f"name=^/{run.name}$",
            )
            # A failed listing says nothing. A successful empty one also
            # covers a failed launch or a removal whose reply was lost.
            if code == 0 and (not container or self.docker("rm", "-f", "-v", container)[0] == 0):
                if run.proc is None or run.proc.poll() is not None:
                    log(f"run {run.name}: cleanup complete")
                    break
            self.stopping.wait(delay)
            delay = min(delay * 2, 30)
        # On shutdown the final sweep and the next startup take over.
        self.release(run)

    def stop_all(self) -> None:
        """The service is going down: stop every run and wait for each."""
        with self._slots:
            self.stopping.set()
            runs = list(self._runs)
        for run in runs:
            run.stop("service_stopped", CANCEL_GRACE_SECONDS)
        for run in runs:
            run.done.wait(CANCEL_GRACE_SECONDS + 40)


def _send(conn: socket.socket, kind: bytes, payload: bytes) -> bool:
    """Send one frame. False when the server is no longer there."""
    try:
        conn.sendall(_FRAME_HEAD.pack(kind, len(payload)) + payload)
        return True
    except OSError:
        return False


def _say(conn: socket.socket, message: dict) -> bool:
    return _send(conn, FRAME_BROKER, json.dumps(message).encode("utf-8"))


def _read_header(conn: socket.socket) -> tuple[dict, bytes]:
    """The request's first line as a JSON object, and the bytes read past it."""
    data = b""
    while b"\n" not in data:
        if len(data) > MAX_HEADER_BYTES:
            raise ValueError("header too long")
        chunk = conn.recv(4096)
        if not chunk:
            raise ValueError("no header")
        data += chunk
    line, _, rest = data.partition(b"\n")
    if len(line) > MAX_HEADER_BYTES:
        raise ValueError("header too long")
    header = json.loads(line)
    if not isinstance(header, dict):
        raise ValueError("header is not an object")
    return header, rest


def _read_payload(conn: socket.socket, size: int, already: bytes) -> bytes:
    parts = [already[:size]]
    have = len(parts[0])
    while have < size:
        chunk = conn.recv(min(1024 * 1024, size - have))
        if not chunk:
            raise ValueError("payload cut short")
        parts.append(chunk)
        have += len(chunk)
    return b"".join(parts)


def _watch_connection(conn: socket.socket, run: Run) -> None:
    """Until the run is over: ``cancel`` from the server, or the connection
    closing, stops the container."""
    while not run.done.is_set():
        try:
            # Cancel is the only possible message after the payload. Even
            # its first byte, or EOF, is enough to stop the run.
            data = conn.recv(1)
        except TimeoutError:
            continue
        except OSError:
            data = b""
        if not run.done.is_set():
            run.stop("cancelled" if data else "disconnected", CANCEL_GRACE_SECONDS)
        return


def _feed(proc: subprocess.Popen, payload: bytes) -> None:
    """Hand the payload to the container's standard input and close it."""
    try:
        assert proc.stdin is not None
        proc.stdin.write(payload)
        proc.stdin.close()
    except (OSError, ValueError):
        pass


def _keep_tail(stream, tail: list[bytes]) -> None:
    """Drain the client's error output, keeping its last 4 KiB in memory."""
    kept = b""
    while True:
        chunk = stream.read1(4096)
        if not chunk:
            break
        kept = (kept + chunk)[-4096:]
    tail.append(kept)


def handle_run(broker: Broker, conn: socket.socket, header: dict, rest: bytes) -> None:
    check = header["op"] == "check"
    job_id = 0 if check else _whole(header.get("job_id"), 0, 2**53)
    size = 0 if check else _whole(header.get("payload_bytes"), 1, MAX_PAYLOAD_BYTES)
    environment_id = _whole(header.get("environment_id"), 0, 2**31)
    expected_image = header.get("expected_image")
    needs_image = header["op"] == "run_checked" or (not check and environment_id != BUILTIN_ENVIRONMENT_ID)
    if job_id is None or size is None or environment_id is None or (needs_image and not isinstance(expected_image, str)):
        _say(conn, {"type": "refused", "reason": "bad_request", "text": "the runner service did not accept the request"})
        return
    name = f"plexus-run-{job_id}-{secrets.token_hex(6)}"
    run = Run(broker, name)
    custom_image = None
    if environment_id != BUILTIN_ENVIRONMENT_ID:
        digest = header.get("digest")
        if isinstance(digest, str):
            # Only root's run list grants execution. A check-only entry never
            # does, and the request's image is a comparison, not a Docker argument.
            custom_image = approved_image(broker.settings, digest, check=check)
    if environment_id != BUILTIN_ENVIRONMENT_ID and not custom_image:
        _say(conn, {"type": "refused", "reason": "unknown_environment", "text": "no matching image is approved for this environment on this server"})
        return
    if not broker.claim(run):
        _say(conn, {"type": "refused", "reason": "busy", "text": "the runner is busy"})
        return
    try:
        payload = b"" if check else _read_payload(conn, size, rest)
        # The first recv may already have read past the entire payload.
        if len(rest) > size:
            _say(conn, {"type": "ended", "reason": "cancelled", "exit_code": -1})
            return
        _run(
            broker, conn, run, job_id, payload, header.get("limits"), check=check, custom_image=custom_image,
            expected_image=expected_image,
        )
    finally:
        if run.proc is None:
            broker.release(run)
        else:
            # Also on an exception, a disconnect or a broken Docker client.
            # The retry survives closing this socket, even during a long outage.
            if run.proc.poll() is None:
                run.stop("disconnected", CANCEL_GRACE_SECONDS)
            threading.Thread(target=broker.retry_cleanup, args=(run,), daemon=True).start()


def _run(
    broker: Broker, conn: socket.socket, run: Run, job_id: int, payload: bytes, asked_limits: object,
    *, check: bool = False, custom_image: str | None = None, expected_image: str | None = None,
) -> None:
    environment: dict | None
    if custom_image:
        environment, problem = {"image": custom_image}, ""
    else:
        environment, problem = broker.builtin()
    if environment is None:
        _say(conn, {"type": "refused", "reason": "not_built", "text": problem})
        return
    # The Built-in tag can move between hello, the offline probe and this
    # request. Run only by the immutable id from this final host lookup.
    if expected_image is not None and environment["image"] != expected_image:
        _say(conn, {"type": "refused", "reason": "image_changed", "text": "the checked runner image changed"})
        return
    if not check and not broker.ensure_network():
        # Never a run on another network than its own.
        _say(conn, {"type": "refused", "reason": "no_network", "text": "the runner could not create the network for runs"})
        return
    limits = broker.limits(None if check else asked_limits)
    if check:
        limits["time_seconds"] = min(30, limits["time_seconds"])
        limits["output_mb"] = 1
        environment = {**environment, "server": socket.gethostname(), "network": "none"}
    command = broker.run_command(run.name, job_id, environment["image"], limits, check=check)

    with run.lock:
        if run.reason or select.select([conn], [], [], 0)[0]:
            # Cancelled, or the server left, before the start: no container.
            _say(conn, {"type": "ended", "reason": run.reason or "cancelled", "exit_code": -1})
            return
        try:
            proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError:
            _say(conn, {"type": "refused", "reason": "no_docker", "text": "Docker does not answer on this server"})
            return
        run.proc = proc
    threading.Thread(target=_watch_connection, args=(conn, run), daemon=True).start()
    started_at = time.monotonic()
    log(f"run {run.name}: started")
    assert proc.stdout is not None and proc.stderr is not None
    tail: list[bytes] = []
    threading.Thread(target=_feed, args=(proc, payload), daemon=True).start()
    errors = threading.Thread(target=_keep_tail, args=(proc.stderr, tail), daemon=True)
    errors.start()
    timer = threading.Timer(limits["time_seconds"], run.stop, ("time_limit", LIMIT_GRACE_SECONDS))
    timer.daemon = True
    timer.start()

    listening = _say(conn, {"type": "started", "run": run.name, "environment": environment, "limits": limits})
    if not listening:
        run.stop("disconnected", CANCEL_GRACE_SECONDS)
    sent = 0
    output_limit = limits["output_mb"] * 1024 * 1024
    while True:
        chunk = proc.stdout.read1(OUTPUT_CHUNK_BYTES)
        if not chunk:
            break
        sent += len(chunk)
        if sent > output_limit:
            run.stop("output_limit", 0)
            listening = False
        if listening and not run.reason and not _send(conn, FRAME_OUTPUT, chunk):
            listening = False
            run.stop("disconnected", CANCEL_GRACE_SECONDS)
    proc.wait()
    timer.cancel()
    errors.join(5)

    code, state = broker.docker("inspect", "--format", "{{.State.OOMKilled}} {{.State.ExitCode}}", run.name)
    out_of_memory = code == 0 and state.startswith("true")
    reason = run.reason or ("memory" if out_of_memory else "exited")
    exit_code = proc.returncode
    log(f"run {run.name}: {reason}, exit code {exit_code}, {int(time.monotonic() - started_at)} s")
    ended = {
        "type": "ended",
        "reason": reason,
        "exit_code": exit_code,
        "limit_seconds": limits["time_seconds"],
        "limit_mb": limits["memory_mb"],
    }
    if not check and exit_code != 0 and reason == "exited" and tail:
        # Goes to the server only, which masks secrets before it stores a line.
        ended["detail"] = tail[0][-2000:].decode("utf-8", "replace")
    # Inspect before removal for OOM reporting, but remove before acknowledging
    # the end when possible. handle_run retains failed removals for retry.
    if broker.docker("rm", "-f", "-v", run.name)[0] == 0:
        with run.lock:
            run.proc = None
    else:
        log(f"run {run.name}: Docker did not remove the container; retrying")
    _say(conn, ended)


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        broker: Broker = self.server.broker  # type: ignore[attr-defined]
        conn: socket.socket = self.request
        conn.settimeout(30)
        try:
            header, rest = _read_header(conn)
            if _whole(header.get("protocol"), PROTOCOL_VERSION, PROTOCOL_VERSION) is None:
                _say(conn, {"type": "refused", "reason": "protocol", "text": "the runner service is another version"})
            elif header.get("op") == "hello":
                environment, problem = broker.builtin()
                _say(
                    conn,
                    {
                        "type": "hello",
                        "protocol": PROTOCOL_VERSION,
                        "version": BROKER_VERSION,
                        "install": broker.install_id,
                        "runner": RUNNER_MINOR,
                        "checked_runs": True,
                        "environments": [environment] if environment else [],
                        "problem": problem,
                        "limits": broker.limits(None),
                        "max_runs": broker.settings["max_runs"],
                        # The per-run firewall rules are not part of this version.
                        "firewall": False,
                    },
                )
            elif header.get("op") in ("run", "run_checked", "check"):
                handle_run(broker, conn, header, rest)
            else:
                _say(conn, {"type": "refused", "reason": "bad_request", "text": "the runner service did not accept the request"})
        except (OSError, ValueError):
            # A request that is not one, or a server that left: nothing to say.
            pass


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32


def main() -> int:
    parser = argparse.ArgumentParser(description="Plexus runner service")
    parser.add_argument("--install-dir", default=os.environ.get("PLEXUS_INSTALL_DIR") or os.getcwd())
    parser.add_argument("--socket", help="default: <install dir>/state/runner/broker.sock")
    parser.add_argument("--conf", help="default: <install dir>/state/runner-status/broker.conf")
    parser.add_argument("--docker", default="docker", help="the Docker client program")
    parser.add_argument("--sweep-only", action="store_true", help="remove this install's run containers and exit")
    args = parser.parse_args()

    install_dir = os.path.realpath(args.install_dir)
    # Two installs on one host never sweep each other's runs.
    install_id = hashlib.sha256(install_dir.encode("utf-8")).hexdigest()[:12]
    socket_path = args.socket or os.path.join(install_dir, "state", "runner", "broker.sock")
    conf_path = args.conf or os.path.join(install_dir, "state", "runner-status", "broker.conf")
    # Cleanup needs no configuration. Even an invalid new setting must not
    # leave a previous run alive. Let systemd retry if Docker is not ready.
    if not Broker({}, args.docker, install_id).sweep():
        return 1
    if args.sweep_only:
        return 0
    try:
        settings = read_settings(conf_path)
        settings["imports"] = os.path.join(install_dir, "state", "runner-status", "imports")
    except (OSError, ValueError) as exc:
        log(f"cannot read the settings: {exc}")
        return 2

    broker = Broker(settings, args.docker, install_id)

    folder = os.path.dirname(socket_path)
    os.makedirs(folder, mode=0o755, exist_ok=True)
    if os.path.lexists(socket_path):
        os.unlink(socket_path)
    previous = os.umask(0o177)
    try:
        server = _Server(socket_path, _Handler)
    finally:
        os.umask(previous)
    server.broker = broker  # type: ignore[attr-defined]
    if os.geteuid() == 0:
        os.chown(socket_path, 0, settings["socket_gid"])
        os.chmod(socket_path, 0o660)

    def _stop(signum, frame) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log(f"listening on {socket_path} (install {install_id}, image {settings['image']})")
    try:
        server.serve_forever()
    finally:
        broker.stop_all()
        server.server_close()
        if os.path.lexists(socket_path):
            os.unlink(socket_path)
        broker.sweep()
    return 0


if __name__ == "__main__":
    sys.exit(main())
