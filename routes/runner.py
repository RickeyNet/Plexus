"""
runner.py - Base playbook runner and registry.

Every automation script subclasses BasePlaybook and registers itself.
The runner executes playbooks as async background tasks, yielding
LogEvent objects that get stored in the DB and streamed via WebSocket.
"""

import asyncio
import json
import os
import re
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
class OutputEvent(LogEvent):
    """A named value a task hands to whatever runs after it
    (``BasePlaybook.output``). The executor keeps the value and writes a log
    line that names it; the value itself is not written to the log."""

    name: str = ""
    value: object = None

    def to_dict(self) -> dict:
        return {"level": self.level, "message": self.message, "host": self.host, "timestamp": self.timestamp}


# The types a task may declare for an output, and the limits on them.
OUTPUT_TYPES = ("string", "integer", "boolean")
MAX_OUTPUTS = 20
OUTPUT_STRING_MAX = 1000
MAX_OUTPUT_BYTES = 16 * 1024
# Names a job gives on its own; a task cannot declare them.
RESERVED_OUTPUTS = frozenset(
    {"status", "job_id", "hosts_ok", "hosts_failed", "hosts_skipped", "devices_ok", "devices_failed"}
)
_OUTPUT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def declared_outputs(playbook_cls: type | None) -> dict[str, str]:
    """The outputs a Python task declares (``outputs_schema``), name to
    type. A declaration with a bad entry, a reserved or repeated name or
    more than ``MAX_OUTPUTS`` entries is refused whole: the task then has no
    outputs."""
    schema = getattr(playbook_cls, "outputs_schema", None) if playbook_cls is not None else None
    if not isinstance(schema, list) or not schema or len(schema) > MAX_OUTPUTS:
        return {}
    declared: dict[str, str] = {}
    for entry in schema:
        name = entry.get("name") if isinstance(entry, dict) else None
        kind = entry.get("type", "string") if isinstance(entry, dict) else None
        if (
            not isinstance(name, str)
            or not _OUTPUT_NAME_RE.match(name)
            or name in RESERVED_OUTPUTS
            or name in declared
            or kind not in OUTPUT_TYPES
        ):
            return {}
        declared[name] = str(kind)
    return declared


def _output_problem(kind: str, value: object) -> str:
    """Why ``value`` cannot be an output of type ``kind``; empty when it can."""
    if kind == "boolean":
        return "" if isinstance(value, bool) else "is not true or false"
    if kind == "integer":
        return "" if isinstance(value, int) and not isinstance(value, bool) else "is not a whole number"
    if not isinstance(value, str):
        return "is not text"
    if len(value) > OUTPUT_STRING_MAX:
        return f"is longer than {OUTPUT_STRING_MAX} characters"
    return "holds a line break or another control character" if _CONTROL_RE.search(value) else ""


class _Outputs:
    """The declared outputs one run emitted, each name's last value."""

    def __init__(self, declared: dict[str, str]) -> None:
        self._declared = declared
        self.values: dict[str, object] = {}

    def record(self, event: OutputEvent) -> LogEvent:
        """Keep the value, and the log line that says what became of it."""
        name = event.name
        kind = self._declared.get(name)
        if kind is None:
            return LogEvent(level="warn", message=f"Output '{name}' is not declared by this task and was dropped.")
        problem = _output_problem(kind, event.value)
        if problem:
            return LogEvent(level="warn", message=f"Output '{name}' was dropped: its value {problem}.")
        again = name in self.values
        # Last in the order of emission: the size limit drops the latest first.
        self.values.pop(name, None)
        self.values[name] = event.value
        if again:
            return LogEvent(level="warn", message=f"Output '{name}' was set more than once; the last value is kept.")
        return LogEvent(level="info", message=f"Output '{name}' set.")

    def fit(self) -> list[LogEvent]:
        """Drop the values over the size kept per job, the latest first."""
        events: list[LogEvent] = []
        while self.values and len(json.dumps(self.values).encode("utf-8")) > MAX_OUTPUT_BYTES:
            name, _ = self.values.popitem()
            events.append(
                LogEvent(level="warn", message=f"Output '{name}' was dropped: the outputs of one job are too large.")
            )
        return events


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
    # The declared outputs the task emitted (``BasePlaybook.output``).
    outputs: dict = field(default_factory=dict)
    # The devices that finished and the ones that failed, as the run's events
    # named them. ``None``: the run did not say which devices they were.
    ok_hosts: list[str] | None = None
    failed_hosts: list[str] | None = None
    # Set when the run did not end by itself: ``not_started`` (nothing was
    # sent to a device) or ``interrupted`` (how far it got is not known).
    end_reason: str | None = None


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

    @property
    def ok_hosts(self) -> list[str] | None:
        """The devices that finished, by the name their events gave;
        ``None`` when a device finished without a name, so the list would
        leave one out."""
        if self._finished_unnamed:
            return None
        return sorted(self._finished - self._errors.keys())

    @property
    def failed_hosts(self) -> list[str]:
        return sorted(self._errors)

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


def host_concurrency_limit(configured: int | None = None) -> int:
    if configured is None:
        try:
            configured = int(os.getenv("APP_PLAYBOOK_HOST_CONCURRENCY", "5"))
        except ValueError:
            configured = 5
    return max(1, configured)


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

    # The named values a run of this task hands to the steps after it in a
    # workflow: [{"name": "new_version", "type": "string", "label": "..."}].
    # Types: string, integer, boolean. At most 20; a name the job gives on
    # its own (status, job_id, hosts_ok, ...) cannot be declared. A value is
    # for the whole job, not per device: ``yield self.output(name, value)``.
    # Never emit a secret: a value that holds one is dropped, not stored.
    outputs_schema: list[dict] = []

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

        limit = host_concurrency_limit(self.host_concurrency)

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

    def output(self, name: str, value: object) -> LogEvent:
        """Hand the named value to the steps after this job in a workflow.
        ``name`` must be declared in ``outputs_schema``; emitted twice, the
        last value is kept."""
        return OutputEvent(level="info", message="", name=name, value=value)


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
    outputs = _Outputs(declared_outputs(playbook_cls))
    raised = False

    try:
        async for event in pb.run(hosts, credentials, template_commands, dry_run):
            if isinstance(event, OutputEvent):
                # The value is kept; the log gets a line that names it only.
                event = outputs.record(event)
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
    closing = outputs.fit() + outcomes.summary_events(len(hosts))
    if event_callback:
        for event in closing:
            await event_callback(event)

    return PlaybookResult(
        status=STATUS_FAILED if raised else outcomes.status(),
        hosts_ok=outcomes.ok,
        hosts_failed=outcomes.failed,
        outputs=dict(outputs.values),
        ok_hosts=outcomes.ok_hosts,
        failed_hosts=outcomes.failed_hosts,
    )
