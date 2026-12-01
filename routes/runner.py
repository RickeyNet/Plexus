"""
runner.py - Base playbook runner and registry.

Every automation script subclasses BasePlaybook and registers itself.
The runner executes playbooks as async background tasks, yielding
LogEvent objects that get stored in the DB and streamed via WebSocket.
"""

import asyncio
import os
import traceback
from collections.abc import AsyncGenerator, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

# ── Registry ─────────────────────────────────────────────────────────────────

_PLAYBOOK_REGISTRY: dict[str, type] = {}


def register_playbook(cls):
    """Decorator: register a BasePlaybook subclass by its filename."""
    _PLAYBOOK_REGISTRY[cls.filename] = cls
    return cls


def get_playbook_class(filename: str):
    return _PLAYBOOK_REGISTRY.get(filename)


def list_registered_playbooks() -> list[dict]:
    return [
        {
            "filename": cls.filename,
            "name": cls.display_name,
            "description": cls.description,
            "tags": cls.tags,
            "requires_template": cls.requires_template,
            "parameters_schema": cls.parameters_schema,
            "supports_dry_run": getattr(cls, "supports_dry_run", True),
        }
        for cls in _PLAYBOOK_REGISTRY.values()
    ]


# ── Data classes ─────────────────────────────────────────────────────────────


@dataclass
class LogEvent:
    level: str  # info, success, error, warn, cmd, dim, sep
    message: str
    host: str = ""
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class HostResult:
    host: str
    status: str  # ok, failed, skipped
    message: str = ""


# Job statuses a run can end in. ``partial``: some devices finished and
# some failed.
STATUS_SUCCESS = "success"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"

# What a playbook's success event says when a device is done.
_FINISHED_MARKER = "Finished processing"
# Summary limits: errors shown per device, and characters per error.
_SUMMARY_ERRORS_PER_HOST = 3
_SUMMARY_ERROR_CHARS = 300


@dataclass
class PlaybookResult:
    status: str  # success, partial, failed
    hosts_ok: int = 0
    hosts_failed: int = 0
    hosts_skipped: int = 0


def _first_line(message: str) -> str:
    """The first line of an event message that has text, cut to a length
    that fits a summary."""
    line = next((part.strip() for part in message.splitlines() if part.strip()), "")
    return line if len(line) <= _SUMMARY_ERROR_CHARS else line[: _SUMMARY_ERROR_CHARS - 3] + "..."


class HostOutcomes:
    """What each device of a run came to, read from the run's events.

    A device failed when an ``error`` event named it, however many did. It
    finished when a ``success`` event said ``Finished processing`` and no
    error named it. Playbooks report through events only, so this is the one
    place that turns them into counts, a job status and the closing summary.
    """

    def __init__(self) -> None:
        self._finished: set[str] = set()
        self._finished_unnamed = 0
        self._errors: dict[str, list[str]] = {}

    def record(self, event: LogEvent) -> None:
        if event.level == "success" and _FINISHED_MARKER in event.message:
            if event.host:
                self._finished.add(event.host)
            else:
                self._finished_unnamed += 1
        elif event.level == "error" and event.host:
            self._errors.setdefault(event.host, []).append(event.message)

    @property
    def ok(self) -> int:
        return len(self._finished - self._errors.keys()) + self._finished_unnamed

    @property
    def failed(self) -> int:
        return len(self._errors)

    def status(self) -> str:
        if not self.failed:
            return STATUS_SUCCESS
        return STATUS_PARTIAL if self.ok else STATUS_FAILED

    def summary_events(self, total_hosts: int) -> list[LogEvent]:
        """The lines that close a run's log: how many devices finished, then
        each failed device with its errors. Empty for a run whose playbook
        reported no device results."""
        ok, failed = self.ok, self.failed
        if not ok and not failed:
            return []
        total = max(total_hosts, ok + failed)
        silent = total - ok - failed
        text = f"Summary: {ok} of {total} devices finished"
        if failed:
            text += f", {failed} failed"
        if silent:
            text += f", {silent} reported no result"
        text += ". Failed devices:" if failed else "."
        level = "error" if not ok else "warn" if failed or silent else "success"
        events = [LogEvent(level="sep", message="=" * 60), LogEvent(level=level, message=text)]
        for host, messages in self._errors.items():
            lines = list(dict.fromkeys(filter(None, map(_first_line, messages))))
            shown = " | ".join(lines[:_SUMMARY_ERRORS_PER_HOST])
            if len(lines) > _SUMMARY_ERRORS_PER_HOST:
                shown += f" | and {len(lines) - _SUMMARY_ERRORS_PER_HOST} more"
            events.append(LogEvent(level="error", message=shown, host=host))
        return events


# ── Base class ───────────────────────────────────────────────────────────────


class BasePlaybook:
    """
    Abstract base for all automation playbooks.

    Subclasses must set:
        filename     - the script filename used for registration
        display_name - human-readable name
        description  - what the playbook does
        tags         - list of keyword tags

    Subclasses must implement:
        async def run(self, hosts, credentials, template_commands, dry_run)
            -> AsyncGenerator[LogEvent, None]

    The run() method is an async generator that yields LogEvent objects
    as the script executes. This allows real-time streaming to the frontend.
    """

    filename: str = ""
    display_name: str = ""
    description: str = ""
    tags: list[str] = []

    # Set to True to indicate this playbook needs a template
    requires_template: bool = False

    # Declarative schema for per-job parameters. Each entry is rendered as a
    # form field in the job-launch modal; the entered values are stored on the
    # job row and assigned to ``self.parameters`` before ``run()`` executes.
    # Shape: [{"name": "collector_ip", "type": "string", "label": "Collector IP",
    #          "required": True, "default": "", "help": "..."}].
    # Supported types: see netcontrol/job_inputs.py (string, text, integer,
    # boolean, choice, multichoice, list, ip, cidr, host, group, secret, plus
    # min/max/regex/choices). A schema stored on the playbook row overrides it.
    parameters_schema: list[dict] = []

    # Whether run() honours ``dry_run`` (previews without changing devices).
    # A playbook that cannot preview sets this to False: the run dialog then
    # offers only "Run and commit", behind a confirmation, and the launch
    # endpoint refuses a dry run.
    supports_dry_run: bool = True

    # Populated by the executor right before run() - never read directly here.
    # ``inputs`` is the same dict as ``parameters`` (the validated typed
    # inputs); ``dry_run`` mirrors the run() argument.
    parameters: dict | None = None
    inputs: dict | None = None
    dry_run: bool = True

    # Per-device_type resolved template command bodies, keyed by the
    # host's Netmiko device_type string.  Populated by the executor when
    # the job's template has vendor-specific variants (Phase 12 of the
    # driver framework).  Empty for legacy single-body templates; in
    # that case playbooks use the flat ``template_commands`` argument as
    # before.  Vendor-aware playbooks (e.g. snmpv3_configurator) consult
    # this map so a mixed-vendor inventory group runs the right command
    # body per host without the operator picking N templates.
    template_by_device_type: dict[str, list[str]] | None = None

    # Maximum number of hosts this playbook processes at once. Subclasses can
    # override this for especially sensitive workflows; otherwise the process
    # wide APP_PLAYBOOK_HOST_CONCURRENCY setting is used.
    host_concurrency: int | None = None

    def commands_for_host(self, host: dict, template_commands: list[str] | None) -> list[str] | None:
        """Return the template body to push to a single host.

        Prefers the vendor-specific body resolved into
        ``template_by_device_type`` for this host's device_type; falls
        back to the flat ``template_commands`` (the generic body / the
        legacy single-template path) so playbooks that don't care about
        per-vendor templates keep working unchanged.
        """
        by_dt = self.template_by_device_type or {}
        dt = host.get("device_type") or ""
        if dt in by_dt:
            return by_dt[dt]
        # The empty-string key is the generic body when at least one
        # vendor variant exists but this host's vendor isn't one of them.
        if "" in by_dt:
            return by_dt[""]
        return template_commands

    async def run(
        self,
        hosts: list[dict],
        credentials: dict,
        template_commands: list[str] | None = None,
        dry_run: bool = True,
    ) -> AsyncGenerator[LogEvent]:
        raise NotImplementedError("Subclasses must implement run()")
        yield  # make it a generator

    async def run_hosts_concurrently(
        self,
        hosts: list[dict],
        worker: Callable[[dict], AsyncGenerator[LogEvent]],
    ) -> AsyncGenerator[LogEvent]:
        """Run a per-host async-generator worker with bounded concurrency.

        Events from different hosts may interleave, but each individual host's
        event order is preserved. A worker that raises fails its own host
        only: the error becomes that host's ``error`` event and the other
        hosts run on. Stopping them would leave each one where its session
        happened to be, with commands sent and the configuration not saved.
        Cancellation (the job was cancelled) still stops every host.
        """
        if not hosts:
            return

        configured = self.host_concurrency
        if configured is None:
            try:
                configured = int(os.getenv("APP_PLAYBOOK_HOST_CONCURRENCY", "5"))
            except ValueError:
                configured = 5
        limit = max(1, configured)

        semaphore = asyncio.Semaphore(limit)
        queue: asyncio.Queue[tuple[LogEvent | None, BaseException | None]] = asyncio.Queue()

        async def run_one(host: dict) -> None:
            try:
                async with semaphore:
                    async for event in worker(host):
                        await queue.put((event, None))
            except Exception as exc:  # noqa: BLE001 - one host's failure stays with that host
                await queue.put((self._host_failure_event(host, exc), None))
            except BaseException as exc:
                await queue.put((None, exc))
            finally:
                await queue.put((None, None))

        tasks = [asyncio.create_task(run_one(host)) for host in hosts]
        remaining = len(tasks)
        try:
            while remaining:
                event, error = await queue.get()
                if event is not None:
                    yield event
                elif error is not None:
                    raise error
                else:
                    remaining -= 1
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _host_failure_event(self, host: dict, exc: Exception) -> LogEvent:
        """The ``error`` event for a host whose worker raised. It always
        names a host, so the executor counts the host as failed."""
        name = str(host.get("hostname") or host.get("ip_address") or host.get("host") or "unknown")
        # The error first, on one line: the closing summary repeats that line.
        error = " ".join(f"{type(exc).__name__}: {exc}".split())
        trace = "".join(traceback.format_exception(exc))
        return self.log_error(
            f"Stopped by an error, the other devices are not affected: {error}\n{trace}",
            host=name,
        )

    # ── Convenience log helpers ──────────────────────────────────────────

    def log_info(self, msg: str, host: str = "") -> LogEvent:
        return LogEvent(level="info", message=msg, host=host)

    def log_success(self, msg: str, host: str = "") -> LogEvent:
        return LogEvent(level="success", message=msg, host=host)

    def log_error(self, msg: str, host: str = "") -> LogEvent:
        return LogEvent(level="error", message=msg, host=host)

    def log_warn(self, msg: str, host: str = "") -> LogEvent:
        return LogEvent(level="warn", message=msg, host=host)

    def log_sep(self) -> LogEvent:
        return LogEvent(level="sep", message="=" * 60)


# ── Executor ─────────────────────────────────────────────────────────────────


async def execute_playbook(
    playbook_cls: type,
    hosts: list[dict],
    credentials: dict,
    template_commands: list[str] | None = None,
    dry_run: bool = True,
    event_callback=None,
    parameters: dict | None = None,
    template_by_device_type: dict[str, list[str]] | None = None,
) -> PlaybookResult:
    """
    Run a playbook and collect results.

    event_callback is an async callable(LogEvent) for real-time streaming.
    """
    pb = playbook_cls()
    pb.parameters = parameters or {}
    pb.inputs = pb.parameters
    pb.dry_run = dry_run
    pb.template_by_device_type = template_by_device_type or {}
    outcomes = HostOutcomes()
    raised = False

    try:
        async for event in pb.run(hosts, credentials, template_commands, dry_run):
            outcomes.record(event)
            if event_callback:
                await event_callback(event)

    except Exception as e:
        error_event = LogEvent(level="error", message=f"Playbook execution failed: {e}\n{traceback.format_exc()}")
        if event_callback:
            await event_callback(error_event)
        raised = True

    # The summary goes out after the counting: its lines repeat the devices'
    # errors and must not be counted as new ones.
    if event_callback:
        for event in outcomes.summary_events(len(hosts)):
            await event_callback(event)

    return PlaybookResult(
        status=STATUS_FAILED if raised else outcomes.status(),
        hosts_ok=outcomes.ok,
        hosts_failed=outcomes.failed,
    )
