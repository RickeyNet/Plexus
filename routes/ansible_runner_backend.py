"""
ansible_runner_backend.py - Ansible execution backend for Plexus.

Translates Plexus inventory/credentials into ansible-runner format,
executes YAML playbooks, and streams events back as LogEvent objects
compatible with the existing job/WebSocket pipeline.
"""

import asyncio
import json
import logging
import os
import shutil
import socket
import tempfile
import threading
import time

import ansible_runner
from netcontrol import ansible_isolation as isolation
from netcontrol.ansible_device_types import (
    DEVICE_TYPE_MAP,
    ansible_connection,
    map_network_os,
    unsupported_notices,
)
from netcontrol.ansible_environments import builtin_pins, check_environment, spec_digest
from netcontrol.ansible_stream import (
    FRAME_BROKER,
    StreamError,
    WorkerStreamReader,
    build_transmit_stream,
    decode_broker_message,
)
from netcontrol.executors import run_long_blocking

from routes.database import JOB_END_INTERRUPTED, JOB_END_NOT_STARTED
from routes.runner import LogEvent, PlaybookResult

_LOGGER = logging.getLogger("plexus.ansible")

# ── Run directories ──────────────────────────────────────────────────────────
#
# Each run gets a private directory (``mkdtemp``: mode 0700, owned by the
# service user) holding the playbook and an inventory with the device
# password; it is removed when the run ends. A run killed hard (the process
# killed, the host losing power) leaves it behind, so starting a run first
# removes this code's run directories that are older than any run can be.

RUN_DIR_PREFIX = "plexus_ansible_"
# A run directory older than this belongs to no running job.
STALE_RUN_DIR_SECONDS = 24 * 3600
# The run directories of this process's runs in progress (never swept).
_ACTIVE_RUN_DIRS: set[str] = set()


def sweep_stale_run_dirs(parent: str | None = None, *, now: float | None = None) -> list[str]:
    """Remove leftover run directories under ``parent`` (the system temp
    directory): only directories named with ``RUN_DIR_PREFIX``, owned by
    this user, not in use by this process and last changed more than
    ``STALE_RUN_DIR_SECONDS`` ago. Returns the paths removed."""
    parent = parent or tempfile.gettempdir()
    now = time.time() if now is None else now
    removed: list[str] = []
    try:
        entries = list(os.scandir(parent))
    except OSError as exc:
        _LOGGER.debug("Cannot list %s for stale Ansible run directories: %s", parent, exc)
        return removed
    for entry in entries:
        try:
            if not entry.name.startswith(RUN_DIR_PREFIX) or not entry.is_dir(follow_symlinks=False):
                continue
            if os.path.abspath(entry.path) in _ACTIVE_RUN_DIRS:
                continue
            info = entry.stat(follow_symlinks=False)
            if hasattr(os, "getuid") and info.st_uid != os.getuid():
                continue
            if now - info.st_mtime < STALE_RUN_DIR_SECONDS:
                continue
            shutil.rmtree(entry.path, ignore_errors=True)
            removed.append(entry.path)
        except OSError as exc:
            _LOGGER.debug("Cannot remove stale Ansible run directory %s: %s", entry.path, exc)
    if removed:
        _LOGGER.warning("Removed %d Ansible run director(ies) left by an interrupted run", len(removed))
    return removed


def new_run_dir() -> str:
    """A new private run directory (mode 0700), after sweeping stale ones."""
    sweep_stale_run_dirs()
    path = os.path.abspath(tempfile.mkdtemp(prefix=RUN_DIR_PREFIX))
    _ACTIVE_RUN_DIRS.add(path)
    return path


def remove_run_dir(path: str) -> None:
    _ACTIVE_RUN_DIRS.discard(path)
    shutil.rmtree(path, ignore_errors=True)


# ── Device type mapping ──────────────────────────────────────────────────────

# The table itself (Netmiko device_type -> ansible_network_os), the
# connection plugin and the device types the image cannot manage live in
# netcontrol/ansible_device_types.py, shared with the dynamic inventory.
_DEVICE_TYPE_MAP = DEVICE_TYPE_MAP
_map_network_os = map_network_os
_ansible_connection = ansible_connection


# ── Inventory generation ─────────────────────────────────────────────────────


def build_inventory(
    hosts: list[dict],
    credentials: dict,
    group_name: str = "plexus_targets",
) -> dict:
    """
    Build an ansible-runner compatible inventory dict from Plexus hosts.

    Args:
        hosts: list of host dicts from the DB (ip_address, hostname, device_type, etc.)
        credentials: dict with username, password, and optional secret
        group_name: Ansible group name for the hosts
    """
    host_entries = {}
    for host in hosts:
        dt = host.get("device_type", "cisco_ios")
        entry = {
            "ansible_host": host["ip_address"],
            "ansible_network_os": _map_network_os(dt),
            "ansible_connection": _ansible_connection(dt),
            "ansible_user": credentials["username"],
            "ansible_password": credentials["password"],
        }
        if credentials.get("secret"):
            entry["ansible_become"] = True
            entry["ansible_become_method"] = "enable"
            entry["ansible_become_password"] = credentials["secret"]

        # Use hostname as the inventory key, fall back to IP
        key = host.get("hostname") or host["ip_address"]
        # Deduplicate keys if multiple hosts share a hostname
        if key in host_entries:
            key = f"{key}_{host['ip_address']}"
        host_entries[key] = entry

    return {
        "all": {
            "children": {
                group_name: {
                    "hosts": host_entries,
                }
            }
        }
    }


# ── Event translation ────────────────────────────────────────────────────────


def _translate_event(event: dict) -> LogEvent | None:
    """Translate an ansible-runner event dict into a Plexus LogEvent."""
    etype = event.get("event", "")
    data = event.get("event_data", {})

    host = data.get("host", "")
    task = data.get("task", "")
    play = data.get("play", "")
    role = data.get("role", "")

    task_label = f"{role} : {task}" if role else task

    if etype == "playbook_on_play_start":
        return LogEvent(level="sep", message=f"PLAY [{play}]")

    if etype == "playbook_on_task_start":
        return LogEvent(level="info", message=f"TASK [{task_label}]")

    if etype == "runner_on_start":
        return LogEvent(level="dim", message=f"Starting: {task_label}", host=host)

    if etype == "runner_on_ok":
        result = data.get("res", {})
        changed = result.get("changed", False)
        label = "CHANGED" if changed else "OK"
        msg = f"{label}: {task_label}"
        # Include stdout if present (e.g., command output)
        stdout = result.get("stdout", "")
        if stdout:
            msg += f"\n{stdout}"
        return LogEvent(level="success", message=msg, host=host)

    if etype == "runner_on_failed":
        result = data.get("res", {})
        err_msg = result.get("msg", "") or result.get("stderr", "") or str(result)
        return LogEvent(
            level="error",
            message=f"FAILED: {task_label} - {err_msg}",
            host=host,
        )

    if etype == "runner_on_skipped":
        return LogEvent(level="dim", message=f"SKIPPED: {task_label}", host=host)

    if etype == "runner_on_unreachable":
        result = data.get("res", {})
        err_msg = result.get("msg", "unreachable")
        return LogEvent(
            level="error",
            message=f"UNREACHABLE: {err_msg}",
            host=host,
        )

    if etype == "runner_item_on_ok":
        item = data.get("res", {}).get("item", "")
        return LogEvent(level="success", message=f"OK (item={item}): {task_label}", host=host)

    if etype == "runner_item_on_failed":
        item = data.get("res", {}).get("item", "")
        err_msg = data.get("res", {}).get("msg", "")
        return LogEvent(
            level="error",
            message=f"FAILED (item={item}): {task_label} - {err_msg}",
            host=host,
        )

    if etype == "playbook_on_stats":
        return None  # Handled separately for summary extraction

    # Ignore internal/verbose events
    return None


class _HostResults:
    """Keep only names, never the entire isolated run's output in memory."""

    def __init__(self) -> None:
        self.ok: set[str] = set()
        self.failed: set[str] = set()
        self.skipped: set[str] = set()

    def record(self, event: dict) -> None:
        etype = event.get("event", "")
        host = event.get("event_data", {}).get("host", "")
        if not host:
            return
        if etype == "runner_on_ok":
            self.ok.add(host)
        elif etype in ("runner_on_failed", "runner_on_unreachable"):
            self.failed.add(host)
        elif etype == "runner_on_skipped":
            self.skipped.add(host)

    def names(self) -> tuple[set[str], set[str], set[str]]:
        return self.ok - self.failed, self.failed, self.skipped - self.ok - self.failed


def _host_results(events: list[dict]) -> tuple[set[str], set[str], set[str]]:
    results = _HostResults()
    for event in events:
        results.record(event)
    return results.names()


def _extract_stats(events: list[dict]) -> tuple[int, int, int]:
    """
    Extract host counts from ansible-runner events.
    Returns (ok, failed, skipped); unreachable hosts count as failed.
    """
    ok, failed, skipped = _host_results(events)
    return len(ok), len(failed), len(skipped)


# ── Main executor ────────────────────────────────────────────────────────────


# Host key checking off for lab/automation use.
_ANSIBLE_CFG = (
    "[defaults]\n"
    "host_key_checking = False\n"
    "timeout = 30\n"
    "gathering = explicit\n"
    "\n[persistent_connection]\n"
    "connect_timeout = 30\n"
    "command_timeout = 30\n"
)
_INVENTORY_FILE = "inventory/hosts.json"


def _run_file_contents(playbook_content: str, inventory: dict) -> dict[str, str]:
    """The files of an ansible-runner run folder, by their path inside it:
    the playbook, ansible.cfg and the inventory. The same for a run in the
    app (written to a run directory) and an isolated run (sent in memory)."""
    return {
        "project/playbook.yml": playbook_content,
        "project/ansible.cfg": _ANSIBLE_CFG,
        _INVENTORY_FILE: json.dumps(inventory, indent=2),
    }


def _write_run_files(tmpdir: str, playbook_content: str, inventory: dict) -> str:
    """Lay out the ansible-runner project under ``tmpdir``: the playbook,
    the inventory and ansible.cfg. Returns the inventory path."""
    for relative, content in _run_file_contents(playbook_content, inventory).items():
        path = os.path.join(tmpdir, *relative.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    return os.path.join(tmpdir, *_INVENTORY_FILE.split("/"))


class _EventStream:
    """Hands each event of a running playbook from the run's thread to the
    event loop, in the order Ansible emitted it, so a line reaches the job
    log while the playbook still runs.

    ``handler`` is ansible-runner's ``event_handler``: it runs in the run's
    thread and only schedules a put on the loop, never waits for it. One
    consumer task translates and delivers the events, so they keep their
    order and the loop is not held. ``finish`` delivers what is queued, then
    stops. If delivery fails or the job is cut off, ``stopped`` asks
    ansible-runner to stop and prevents any more events from queuing."""

    _END = object()

    def __init__(self, event_callback=None):
        self._loop = asyncio.get_running_loop()
        self._callback = event_callback
        self._queue: asyncio.Queue = asyncio.Queue()
        self.stopped = threading.Event()
        self._ended = False
        # Every event handed over, in order, and the ids of those events.
        self.events: list[dict] = []
        self.seen: set[str] = set()
        self._task = asyncio.create_task(self._consume())

    def handler(self, event: dict) -> bool:
        """Called by ansible-runner in the run's thread for every event.
        True keeps the event in the run's artifacts as well."""
        if not self.stopped.is_set():
            try:
                self._loop.call_soon_threadsafe(self._queue.put_nowait, event)
            except RuntimeError:
                # The event loop is closed (the app is shutting down).
                self.stopped.set()
        return True

    async def deliver(self, event: dict) -> None:
        self.events.append(event)
        uuid = event.get("uuid")
        if uuid:
            self.seen.add(uuid)
        log_event = _translate_event(event)
        if log_event and self._callback:
            await self._callback(log_event)

    async def _consume(self) -> None:
        try:
            while True:
                event = await self._queue.get()
                if event is self._END:
                    return
                await self.deliver(event)
        finally:
            # A broken log must stop the run even before finish() is called.
            self.stopped.set()

    async def finish(self, *, cancelled: bool = False) -> None:
        """Drain the log without letting a callback error replace cancellation."""
        self.stopped.set()
        if not self._ended:
            self._ended = True
            self._queue.put_nowait(self._END)
        try:
            await self._task
        except Exception:
            if not cancelled:
                raise
            _LOGGER.warning("Ansible log delivery failed during a cancelled run", exc_info=True)


def _run_in_private_dir(
    stream: _EventStream, playbook_content: str, inventory: dict, extra_vars: dict | None, dry_run: bool
) -> tuple[str, list[dict]]:
    """Keep the run files alive until Ansible exits, even if the task awaiting
    this thread has already been cancelled."""
    tmpdir = new_run_dir()
    try:
        inventory_path = _write_run_files(tmpdir, playbook_content, inventory)
        # Cancellation may have arrived while preparing the files.
        if stream.stopped.is_set():
            raise asyncio.CancelledError
        runner = ansible_runner.run(
            private_data_dir=tmpdir,
            playbook="playbook.yml",
            inventory=inventory_path,
            extravars=extra_vars or {},
            cmdline="--check --diff" if dry_run else None,
            quiet=True,
            event_handler=stream.handler,
            cancel_callback=stream.stopped.is_set,
        )
        # runner.events reads one JSON file per event, before cleanup.
        return runner.status, [] if stream.stopped.is_set() else list(runner.events)
    finally:
        try:
            remove_run_dir(tmpdir)
        except Exception as exc:
            _LOGGER.debug("Failed to clean up temp directory %s: %s", tmpdir, exc)


async def execute_ansible_playbook(
    playbook_content: str,
    hosts: list[dict],
    credentials: dict,
    group_name: str = "plexus_targets",
    dry_run: bool = False,
    extra_vars: dict | None = None,
    event_callback=None,
    job_id: int | None = None,
    selected_environment: dict | None = None,
) -> PlaybookResult:
    """
    Execute an Ansible YAML playbook via ansible-runner: in an isolated
    environment where the runner service answers, else inside the server
    (``APP_ANSIBLE_ISOLATION``, see ``netcontrol.ansible_isolation``).

    Args:
        playbook_content: YAML string of the playbook
        hosts: list of host dicts from Plexus inventory
        credentials: dict with username, password, secret
        group_name: inventory group name
        dry_run: if True, run in --check mode
        extra_vars: additional variables to pass
        event_callback: async callable(LogEvent), awaited for each event
            while the playbook runs (in order, each event once)
        job_id: the job this run belongs to (names the isolated run)
        selected_environment: catalogue snapshot taken when the queue claimed this job

    Returns:
        PlaybookResult with host counts
    """
    environment, in_app_warning, refusal = await _isolation_choice(selected_environment)
    if refusal:
        if event_callback:
            await event_callback(
                LogEvent(
                    level="error",
                    message=f"The playbook was not started: {refusal}.",
                )
            )
        return PlaybookResult(
            status="failed", hosts_ok=0, hosts_failed=len(hosts), hosts_skipped=0, end_reason=JOB_END_NOT_STARTED
        )
    if environment is not None:
        return await _execute_isolated(
            playbook_content, hosts, credentials, group_name, dry_run, extra_vars, event_callback, environment, job_id
        )

    try:
        inventory = build_inventory(hosts, credentials, group_name)

        # Emit start event
        if event_callback:
            if selected_environment:
                await event_callback(LogEvent(
                    level="info",
                    message=f"In-server run: environment Built-in version {selected_environment['version']}.",
                ))
            if in_app_warning:
                await event_callback(
                    LogEvent(
                        level="warn",
                        message=f"This playbook runs inside the Plexus server, not in an isolated "
                        f"environment: {in_app_warning}.",
                    )
                )
            await event_callback(
                LogEvent(
                    level="info",
                    message=f"Launching Ansible playbook ({len(hosts)} host(s), "
                    f"group={group_name}, check_mode={dry_run})",
                )
            )
            # A device type with no usable collection fails for a reason
            # Ansible's own error does not give: say it before the run.
            for notice in unsupported_notices(host.get("device_type", "cisco_ios") for host in hosts):
                await event_callback(LogEvent(level="warn", message=notice))

        # A whole run holds its thread for minutes: it gets the dedicated
        # pool, so it never queues logins and short to_thread calls.
        # Each event is handed to the loop as Ansible emits it, so the log
        # fills while the playbook runs.
        stream = _EventStream(event_callback)
        cancelled = False
        try:
            runner_status, artifact_events = await run_long_blocking(
                "ansible", _run_in_private_dir, stream, playbook_content, inventory, extra_vars, dry_run
            )
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            # Also when the run raised or the job was cut off: the lines
            # emitted until then are delivered before anything else is said.
            await stream.finish(cancelled=cancelled)

        # The run's artifacts hold every event too. Deliver any that did not
        # come through the stream, so none is lost and none is shown twice.
        for ev in artifact_events:
            if ev.get("uuid") not in stream.seen:
                await stream.deliver(ev)
        all_events = stream.events

        # Extract summary stats
        ok_names, failed_names, _ = _host_results(all_events)
        ok, failed, skipped = _extract_stats(all_events)

        # Emit summary
        status = "failed" if runner_status == "failed" or failed > 0 else "success"
        if event_callback:
            await event_callback(
                LogEvent(
                    level="sep",
                    message="=" * 60,
                )
            )
            summary_level = "success" if status == "success" else "error"
            await event_callback(
                LogEvent(
                    level=summary_level,
                    message=f"Playbook finished: {runner_status} (ok={ok} failed={failed} skipped={skipped})",
                )
            )

        return PlaybookResult(
            status=status,
            hosts_ok=ok,
            hosts_failed=failed,
            hosts_skipped=skipped,
            ok_hosts=sorted(ok_names),
            failed_hosts=sorted(failed_names),
        )

    except Exception as e:
        _LOGGER.error("Ansible playbook execution error: %s", e, exc_info=True)
        if event_callback:
            await event_callback(
                LogEvent(
                    level="error",
                    message=f"Ansible execution failed: {e}",
                )
            )
        return PlaybookResult(status="failed", hosts_ok=0, hosts_failed=len(hosts), hosts_skipped=0)


# ── Isolated runs ────────────────────────────────────────────────────────────
#
# The playbook runs in a container of its own, started by the runner service
# on the host. Nothing is written to the app's disk: the run folder travels
# in memory, and the events come back as lines the app reads as data.

# How long a cancelled job waits for the service to say the run stopped. Under
# the job's own wind-down wait; the service finishes the stop alone after it.
_ISOLATED_CANCEL_WAIT_SECONDS = 3.0
_HALF_CHANGED_LINE = "A device may be left half changed: check it before you run this again."
# The runner statuses that say a playbook ran to its end.
_RAN_TO_END = ("successful", "failed")


# One successful offline probe per immutable image and release pin set.
# The broker compares the image id again when starting each container.
_verified_builtin: tuple[str, str] | None = None


async def _builtin_image_problem(selected: dict, image: str) -> str | None:
    global _verified_builtin
    check = selected.get("check_result") or {}
    if check.get("ok") and check.get("image") == image:
        return None
    if selected["id"] != isolation.BUILTIN_ENVIRONMENT_ID and check:
        return "check this copy of Built-in again in Settings > Ansible Environments"

    key = (image, spec_digest(selected["pins"]))
    if not check and _verified_builtin == key:
        return None
    verified = await check_environment(isolation.BUILTIN_ENVIRONMENT_ID, selected["pins"])
    if not verified.get("ok") or verified.get("image") != image:
        return "the Built-in image could not be verified against this version. Check the runner image and its pins"
    _verified_builtin = key
    return None


async def _isolation_choice(selected: dict | None = None) -> tuple[dict | None, str | None, str | None]:
    """Where this run goes: the environment of an isolated run, or the
    warning for a run inside the server, or why the run is refused. All
    three ``None``: inside the server with nothing to say (no runner service
    is set up here, as on a development machine)."""
    custom = selected is not None and selected["id"] != isolation.BUILTIN_ENVIRONMENT_ID
    if selected and selected["pins"] != builtin_pins():
        if not custom:
            # A different release may have advanced the shared catalogue.
            # In particular, do not fall back to this server's older packages.
            return None, None, "this server's release does not match the selected Built-in version"
        check = selected["check_result"]
        if not check.get("ok") or not check.get("image"):
            return None, None, "check this environment version in Settings > Ansible Environments before running it"
        return {**selected, "digest": spec_digest(selected["pins"]), "expected_image": check["image"]}, None, None
    mode = isolation.isolation_mode()
    if not custom and mode == isolation.MODE_AUTO and not isolation.broker_expected():
        return None, None, None
    try:
        answer = await isolation.hello()
    except isolation.BrokerUnavailable as exc:
        environment, problem = None, str(exc)
    else:
        environment = isolation.environment_of(answer)
        problem = str(answer.get("problem") or "the runner service has no Built-in environment on this server")
    if environment is not None:
        if selected:
            image = environment.get("image")
            if not image or not answer.get("checked_runs"):
                return None, None, "update and restart the runner service to verify the Built-in image"
            mismatch = await _builtin_image_problem(selected, image)
            if mismatch:
                return None, None, mismatch
            environment = {
                **environment,
                "name": selected["name"],
                "version": selected["version"],
                "expected_image": image,
            }
        return environment, None, None
    if custom:
        return None, None, problem
    if mode == isolation.MODE_REQUIRED:
        return None, None, f"{problem}. This server runs Ansible tasks only in an isolated environment (APP_ANSIBLE_ISOLATION=required)"
    return None, problem, None


class _IsolatedEnd:
    """How the reading of an isolated run ended."""

    def __init__(self) -> None:
        self.runner_status = ""
        self.explanation = ""
        self.saw_end_mark = False
        self.saw_stats = False
        # The service's last message (``ended`` or ``refused``), if it came.
        self.message: dict = {}
        # Why the reading stopped before the service said how the run ended.
        self.lost = ""


class _LogDeliveryFailed(Exception):
    """Stop the run without sending another line to its broken callback."""


async def _read_isolated_run(conn: isolation.RunConnection, results: _HostResults, deliver, task_started=None) -> _IsolatedEnd:
    """Read a run to its end, delivering each event as it arrives."""
    end = _IsolatedEnd()
    reader = WorkerStreamReader()
    try:
        async for kind, payload in conn.frames():
            if kind == FRAME_BROKER:
                message = decode_broker_message(payload)
                if message.get("type") in ("ended", "refused"):
                    end.message = message
                continue
            for item, value in reader.feed(payload):
                if item == "event":
                    if task_started and value["event"] in (
                        "playbook_on_task_start", "runner_on_start", "runner_on_failed", "runner_on_unreachable"
                    ):
                        task_started(value["event_data"].get("task"))
                    if value["event"] == "playbook_on_stats":
                        end.saw_stats = True
                    results.record(value)
                    log_event = _translate_event(value)
                    if log_event:
                        await deliver(log_event)
                elif item == "status":
                    end.runner_status = value["status"]
                    if value.get("job_explanation"):
                        end.explanation = str(value["job_explanation"])[:2000]
                elif item == "eof":
                    end.saw_end_mark = True
    except isolation.BrokerClosed:
        end.lost = "The runner service stopped before the run finished."
    except isolation.BrokerSilent:
        end.lost = f"The run sent nothing for {int(isolation.IDLE_TIMEOUT_SECONDS)} seconds and was stopped."
    except StreamError as exc:
        end.lost = f"{exc} The run was stopped."
    return end


def _duration_text(seconds: int) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        minutes = seconds // 60
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    return f"{seconds} second{'s' if seconds != 1 else ''}"


def _number(value, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _interruption_line(end: _IsolatedEnd) -> str:
    """What cut the run short, in a sentence for the job log."""
    if end.lost:
        return end.lost
    message = end.message
    reason = message.get("reason")
    if reason == "time_limit":
        return f"The run passed its time limit of {_duration_text(_number(message.get('limit_seconds')))} and was stopped."
    if reason == "memory":
        return f"The run used more than {_number(message.get('limit_mb'))} MiB of memory and was stopped."
    if reason == "output_limit":
        return "The run wrote more output than allowed and was stopped."
    if reason == "service_stopped":
        return "The runner service was stopped before the run finished."
    return (
        "The run's container stopped before the playbook finished "
        f"(exit code {_number(message.get('exit_code'), -1)})."
    )


async def _execute_isolated(
    playbook_content: str,
    hosts: list[dict],
    credentials: dict,
    group_name: str,
    dry_run: bool,
    extra_vars: dict | None,
    event_callback,
    environment: dict,
    job_id: int | None,
    *,
    pinned: bool = False,
    device_socket: socket.socket | None = None,
    task_started=None,
) -> PlaybookResult:
    """Run the playbook in a container of ``environment`` through the runner
    service. The same lines, counts and result as a run inside the server;
    a run that was cut short ends ``failed`` with ``end_reason``
    ``interrupted`` and a line naming the cause."""

    async def deliver(event: LogEvent) -> None:
        if not event_callback:
            return
        try:
            await event_callback(event)
        except Exception as exc:
            # A callback can raise during its own cancellation cleanup.
            # The caller's cancellation must still win.
            task = asyncio.current_task()
            if task and task.cancelling():
                raise asyncio.CancelledError from None
            raise _LogDeliveryFailed from exc

    async def say(level: str, message: str) -> None:
        await deliver(LogEvent(level=level, message=message))

    conn: isolation.RunConnection | None = None
    results = _HostResults()
    try:
        inventory = build_inventory(hosts, credentials, group_name)
        names = set(inventory["all"]["children"][group_name]["hosts"])
        settings: dict = {"playbook": "playbook.yml", "inventory": _INVENTORY_FILE, "extravars": extra_vars or {}}
        if dry_run:
            settings["cmdline"] = "--check --diff"
        files = _run_file_contents(playbook_content, inventory)
        if pinned:
            files["project/ansible.cfg"] = (
                _ANSIBLE_CFG.replace("host_key_checking = False", "host_key_checking = True")
                + "\n[paramiko_connection]\nhost_key_auto_add = False\nlook_for_keys = False\n"
            )
        payload = build_transmit_stream({path: content.encode("utf-8") for path, content in files.items()}, settings)

        await say(
            "info",
            f"Launching Ansible playbook ({len(hosts)} host(s), group={group_name}, check_mode={dry_run})",
        )
        for notice in unsupported_notices(host.get("device_type", "cisco_ios") for host in hosts):
            await say("warn", notice)
        network = environment.get("network") or "open"
        if pinned:
            network = "device" if device_socket is not None else "none"
        await say(
            "info",
            f"Isolated run: environment {environment.get('name') or 'Built-in'} "
            f"version {environment.get('version')}, network {network}.",
        )

        header: dict = {"job_id": job_id or 0, "environment_id": _number(environment.get("id"))}
        if "expected_image" in environment:
            header["expected_image"] = environment["expected_image"]
        if "digest" in environment:
            header["digest"] = environment["digest"]
        if pinned:
            if device_socket is not None:
                header["device"] = [hosts[0]["ip_address"], hosts[0]["port"]]
            conn = await isolation.RunConnection.site(header, payload, device_socket)
        else:
            conn = await isolation.RunConnection.open(header, payload)
        end = await _read_isolated_run(conn, results, deliver, task_started)

        if end.message.get("type") == "refused":
            await say("error", f"The playbook was not started: {end.message.get('text') or 'the runner refused it'}.")
            return PlaybookResult(
                status="failed", hosts_ok=0, hosts_failed=len(hosts), hosts_skipped=0, end_reason=JOB_END_NOT_STARTED
            )

        ok_names, failed_names, skipped_names = results.names()
        if pinned and end.message.get("stopped") is not True:
            end.lost = "The site runner did not confirm container removal."
        if (
            not end.lost
            and end.message.get("reason") == "exited"
            and end.saw_end_mark
            and (end.runner_status != "successful" or end.message.get("exit_code") == 0)
        ):
            # The playbook ran to its end, or Ansible itself could not start it.
            if end.runner_status not in _RAN_TO_END:
                await say("error", f"Ansible execution failed: {end.explanation or end.runner_status or 'no result'}")
                failed_names = names - ok_names
                skipped_names = set()
            status = "success" if end.runner_status == "successful" and not failed_names else "failed"
            await say("sep", "=" * 60)
            await say(
                "success" if status == "success" else "error",
                f"Playbook finished: {end.runner_status} "
                f"(ok={len(ok_names)} failed={len(failed_names)} skipped={len(skipped_names)})",
            )
            return PlaybookResult(
                status=status,
                hosts_ok=len(ok_names),
                hosts_failed=len(failed_names),
                hosts_skipped=len(skipped_names),
                ok_hosts=sorted(ok_names),
                failed_hosts=sorted(failed_names),
            )

        # A task's OK does not mean the host finished the playbook. Until
        # the final stats arrive none of these results is definitive.
        if not end.saw_stats:
            ok_names.clear()
            skipped_names.clear()
        failed_names = failed_names | (names - ok_names - skipped_names)
        detail = str(end.message.get("detail") or "").strip()
        if detail:
            await say("dim", detail[-2000:])
        await say("sep", "=" * 60)
        await say("error", _interruption_line(end))
        await say("error", _HALF_CHANGED_LINE)
        await say(
            "error",
            f"Playbook interrupted (ok={len(ok_names)} failed={len(failed_names)} skipped={len(skipped_names)})",
        )
        return PlaybookResult(
            status="failed",
            hosts_ok=len(ok_names),
            hosts_failed=len(failed_names),
            hosts_skipped=len(skipped_names),
            ok_hosts=sorted(ok_names),
            failed_hosts=sorted(failed_names),
            end_reason=JOB_END_INTERRUPTED,
        )

    except asyncio.CancelledError:
        # The playbook really stops: the service stops the container.
        if conn is not None:
            confirmed = await conn.cancel(12 if pinned else _ISOLATED_CANCEL_WAIT_SECONDS)
            if pinned and confirmed:
                raise isolation.StopConfirmed from None
        raise
    except _LogDeliveryFailed:
        # Stop immediately, before reporting a failure. Cancellation during
        # this bounded wait propagates just as it does during a healthy run.
        if conn is not None:
            await conn.cancel(_ISOLATED_CANCEL_WAIT_SECONDS)
        _LOGGER.error("Ansible log delivery failed; stopped the isolated run")
        return PlaybookResult(
            status="failed",
            hosts_ok=0,
            hosts_failed=len(hosts),
            hosts_skipped=0,
            end_reason=JOB_END_INTERRUPTED if conn is not None else JOB_END_NOT_STARTED,
        )
    except isolation.BrokerUnavailable as exc:
        await say("error", f"The playbook was not started: {exc}.")
        return PlaybookResult(
            status="failed", hosts_ok=0, hosts_failed=len(hosts), hosts_skipped=0, end_reason=JOB_END_NOT_STARTED
        )
    except Exception as exc:
        if conn is not None:
            await conn.cancel(_ISOLATED_CANCEL_WAIT_SECONDS)
        _LOGGER.error("Isolated Ansible playbook execution error: %s", type(exc).__name__)
        await say("error", "Ansible execution failed. Check the runner service on this server.")
        return PlaybookResult(
            status="failed",
            hosts_ok=0,
            hosts_failed=len(hosts),
            hosts_skipped=0,
            # Past the hand-over nobody knows how far the playbook got.
            end_reason=JOB_END_INTERRUPTED if pinned or conn is not None else JOB_END_NOT_STARTED,
        )
    finally:
        # Closing the connection stops a run that is still going.
        if conn is not None:
            await conn.close()
