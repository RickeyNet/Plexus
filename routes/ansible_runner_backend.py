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
import tempfile
import threading
import time

import ansible_runner
from netcontrol.ansible_device_types import (
    DEVICE_TYPE_MAP,
    ansible_connection,
    map_network_os,
    unsupported_notices,
)
from netcontrol.executors import run_long_blocking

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


def _host_results(events: list[dict]) -> tuple[set[str], set[str], set[str]]:
    """
    The inventory names of the hosts that ended ok, failed and skipped, from
    ansible-runner events; unreachable hosts count as failed.
    """
    hosts_ok = set()
    hosts_failed = set()
    hosts_unreachable = set()
    hosts_skipped = set()

    for ev in events:
        etype = ev.get("event", "")
        host = ev.get("event_data", {}).get("host", "")
        if not host:
            continue
        if etype == "runner_on_ok":
            hosts_ok.add(host)
        elif etype == "runner_on_failed":
            hosts_failed.add(host)
        elif etype == "runner_on_unreachable":
            hosts_unreachable.add(host)
        elif etype == "runner_on_skipped":
            hosts_skipped.add(host)

    # Hosts that failed or were unreachable should not be counted as ok
    pure_ok = hosts_ok - hosts_failed - hosts_unreachable
    failed = hosts_failed | hosts_unreachable
    return pure_ok, failed, hosts_skipped - pure_ok - failed


def _extract_stats(events: list[dict]) -> tuple[int, int, int]:
    """
    Extract host counts from ansible-runner events.
    Returns (ok, failed, skipped); unreachable hosts count as failed.
    """
    ok, failed, skipped = _host_results(events)
    return len(ok), len(failed), len(skipped)


# ── Main executor ────────────────────────────────────────────────────────────


def _write_run_files(tmpdir: str, playbook_content: str, inventory: dict) -> str:
    """Lay out the ansible-runner project under ``tmpdir``: the playbook,
    the inventory and ansible.cfg. Returns the inventory path."""
    project_dir = os.path.join(tmpdir, "project")
    inventory_dir = os.path.join(tmpdir, "inventory")
    os.makedirs(project_dir, exist_ok=True)
    os.makedirs(inventory_dir, exist_ok=True)

    with open(os.path.join(project_dir, "playbook.yml"), "w", encoding="utf-8") as f:
        f.write(playbook_content)

    inventory_path = os.path.join(inventory_dir, "hosts.json")
    with open(inventory_path, "w", encoding="utf-8") as f:
        json.dump(inventory, f, indent=2)

    # Host key checking off for lab/automation use
    with open(os.path.join(project_dir, "ansible.cfg"), "w", encoding="utf-8") as f:
        f.write("[defaults]\n")
        f.write("host_key_checking = False\n")
        f.write("timeout = 30\n")
        f.write("gathering = explicit\n")
        f.write("\n[persistent_connection]\n")
        f.write("connect_timeout = 30\n")
        f.write("command_timeout = 30\n")
    return inventory_path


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
) -> PlaybookResult:
    """
    Execute an Ansible YAML playbook via ansible-runner.

    Args:
        playbook_content: YAML string of the playbook
        hosts: list of host dicts from Plexus inventory
        credentials: dict with username, password, secret
        group_name: inventory group name
        dry_run: if True, run in --check mode
        extra_vars: additional variables to pass
        event_callback: async callable(LogEvent), awaited for each event
            while the playbook runs (in order, each event once)

    Returns:
        PlaybookResult with host counts
    """
    try:
        inventory = build_inventory(hosts, credentials, group_name)

        # Emit start event
        if event_callback:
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
