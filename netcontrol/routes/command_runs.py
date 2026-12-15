"""Command runner: read-only show commands on inventory hosts, the output kept
per host, two runs compared (``/api/command-runs``; docs/command-runner.md).

Feature ``jobs`` (starting a run: ``jobs.write``), gated where the router is
mounted. Object scope: a run goes only to hosts the caller may change, like a
job; a caller reads the hosts of a run in their own inventory groups, and a
run with none of them is an unknown run.

What may be sent is each driver's allow list
(``netcontrol/drivers/show_commands.py``), checked when the run is asked for
and again right before each device is sent anything. A command no chosen
device allows refuses the run; one that only some allow is recorded as not
allowed on the others and never sent there. Sessions never enter
configuration mode.

Output can hold secrets, so it is masked like any captured configuration
(``config_visibility``). Runs go with the job history retention.

``netcontrol/routes/alert_commands.py`` runs an alert's commands with the
same parts (``sign_in``, ``skip_reason``, ``launch``); those runs stay with
the alert.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from netcontrol.account_rules import API_TOKEN_USER
from netcontrol.drivers import get_driver, registered_device_types, supports_cli
from netcontrol.drivers.show_commands import SET_LABELS, command_rejected, normalise_command
from netcontrol.executors import run_long_blocking
from netcontrol.managed_targets import send_refusal, session_owns_credential
from netcontrol.object_scope import group_filter, request_scope, require_group, require_hosts, scope_exempt, scoped
from netcontrol.routes import state
from netcontrol.routes.config_visibility import mask_config_rows
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    _get_session,
    _read_show_commands,
    compute_config_diff_async,
    credential_session,
    device_login,
    require_credential_access,
)
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.command_runs")

router = APIRouter(prefix="/api/command-runs")

MAX_HOSTS = 500
MAX_COMMANDS = 20
# Sessions of one run at once, and runs at once (every server counted).
HOST_CONCURRENCY = 8
MAX_ACTIVE_RUNS = 5
READ_TIMEOUT_SECONDS = 60
# The most text kept of one command's output.
MAX_OUTPUT_CHARS = 256_000

RUN_NOT_FOUND = "Command run not found"
RUN_HOST_NOT_FOUND = "Device not found in this run"
NOT_ALLOWED = "Not on the allow list of this device type; not sent"


class CommandRunCreate(BaseModel):
    """``host_ids`` or ``group_id``, and ``sets``, ``commands`` or both."""

    name: str = Field(default="", max_length=100)
    host_ids: list[int] = Field(default_factory=list, max_length=MAX_HOSTS)
    group_id: int | None = None
    sets: list[str] = Field(default_factory=list, max_length=len(SET_LABELS))
    commands: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=MAX_COMMANDS)
    credential_id: int | None = None


def catalog() -> list[dict[str, Any]]:
    """Per platform: its device types, allowed commands and sets."""
    platforms: dict[str, dict[str, Any]] = {}
    for device_type in registered_device_types():
        driver = get_driver(device_type)
        if not driver.show_commands.allowed:
            continue
        entry = platforms.setdefault(
            driver.display_name,
            {
                "label": driver.display_name,
                "device_types": [],
                "allowed": list(driver.show_commands.allowed),
                "sets": {key: list(commands) for key, commands in driver.show_commands.sets.items()},
            },
        )
        entry["device_types"].append(device_type)
    return sorted(platforms.values(), key=lambda entry: entry["label"].lower())


def plan_host(device_type: str, sets: list[str], commands: list[str]) -> tuple[list[str], list[str]]:
    """What a run means on one device type: the commands to send (its own of
    each set, then the typed ones it allows) and the typed ones it refuses."""
    allowed = get_driver(device_type).show_commands
    send = [command for key in sets for command in allowed.sets.get(key, ())]
    refused: list[str] = []
    for command in commands:
        (send if allowed.allows(command) else refused).append(command)
    return list(dict.fromkeys(send)), refused


def _typed_commands(commands: list[str]) -> list[str]:
    """The typed commands, tidied; 400 for text that is not a plain command."""
    tidy: list[str] = []
    for command in commands:
        if not command.strip():
            continue
        normal = normalise_command(command)
        if normal is None:
            raise HTTPException(
                400,
                f"Not a plain show command: {command.strip()[:80]!r}. Pipes, redirection and special characters "
                "are not accepted",
            )
        tidy.append(normal)
    return list(dict.fromkeys(tidy))


async def readable_groups(request: Request) -> frozenset[int] | None:
    """The caller's readable inventory groups; ``None``: no limit."""
    return (await group_filter(request)).get("group_ids")


async def target_hosts(request: Request, *, host_ids: list[int], group_id: int | None) -> list[dict]:
    """The hosts a run or a state capture is asked for, each one the caller
    may change; 400 without exactly one of the two."""
    if group_id is not None:
        if host_ids:
            raise HTTPException(400, "Choose devices or an inventory group, not both")
        await require_group(request, group_id, write=True, not_found="Inventory group not found")
        hosts = await db.get_hosts_for_group(group_id)
        if not hosts:
            raise HTTPException(400, "No devices in this inventory group")
    elif host_ids:
        hosts = await require_hosts(request, host_ids, write=True)
        if not hosts:
            raise HTTPException(404, "Host not found")
    else:
        raise HTTPException(400, "Choose at least one device or an inventory group")
    if len(hosts) > MAX_HOSTS:
        raise HTTPException(400, f"A run covers at most {MAX_HOSTS} devices")
    return hosts


def failure_text(exc: BaseException) -> str:
    """Why no session opened, safe to show: the kind of error, never its text."""
    kind = type(exc).__name__
    lowered = kind.lower()
    if "authentication" in lowered:
        return "The device refused the sign-in"
    if "timeout" in lowered:
        return "No answer over SSH"
    return f"The SSH session failed ({kind}); see the server log"


def _tidy_output(text: str) -> tuple[str, bool]:
    """Output as stored: plain line ends, no trailing blanks, no NUL (the
    database refuses it), cut to ``MAX_OUTPUT_CHARS``; and whether it was cut."""
    lines = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    tidy = "\n".join(line.rstrip() for line in lines).strip("\n")
    return tidy[:MAX_OUTPUT_CHARS], len(tidy) > MAX_OUTPUT_CHARS


async def _read_host(host: dict, credential: dict, commands: list[str], refused: list[str]) -> tuple[str, str, list]:
    """Send one host its commands: its status, error and result per command."""
    outputs: list[dict[str, Any]] = [
        {"command": command, "status": "not_allowed", "error": NOT_ALLOWED} for command in refused
    ]
    allowed = get_driver(host.get("device_type")).show_commands
    if not all(allowed.allows(command) for command in commands):
        # plan_host lets nothing else through: a guard against a later caller.
        return "failed", NOT_ALLOWED, outputs
    try:
        answers = await run_long_blocking(
            "ssh",
            _read_show_commands,
            host,
            credential,
            tuple(commands),
            read_timeout=READ_TIMEOUT_SECONDS,
            # The allow list checked is the inventory type's: no other is tried.
            autodetect=False,
            enable_optional=True,
        )
    except Exception as exc:  # noqa: BLE001 - one device must not end the run
        LOGGER.warning("command run: host %s not read: %s", host.get("id"), type(exc).__name__)
        return "failed", failure_text(exc), outputs
    read = []
    for command in commands:
        text, error = answers.get(command, ("", "NotRead"))
        output, truncated = _tidy_output(text)
        result = {"command": command, "status": "ok", "output": output, "error": "", "truncated": truncated}
        if error:
            late = "timeout" in error.lower()
            result.update(
                status="failed",
                error="The device did not finish answering in time" if late else f"Not read ({error})",
            )
        elif command_rejected(output):
            result.update(status="failed", error="The device does not accept this command")
        read.append(result)
    good = sum(1 for result in read if result["status"] == "ok")
    outputs = read + outputs
    if not good:
        return "failed", "No command was answered", outputs
    return ("success" if good == len(outputs) else "partial"), "", outputs


async def _heartbeat(run_id: int) -> None:
    while True:
        await asyncio.sleep(db.COMMAND_RUN_HEARTBEAT_SECONDS)
        try:
            await db.touch_command_run(run_id)
        except Exception as exc:  # noqa: BLE001 - the next beat tries again
            LOGGER.warning("command run %s: heartbeat failed: %s", run_id, type(exc).__name__)


def launch(run_id: int, work: list[tuple[int, dict, list[str], list[str]]], credential: dict) -> asyncio.Future:
    """Start ``execute_run`` on its own and return its task."""
    login = {**credential, "secret": credential.get("secret") or ""}
    return supervise_task(asyncio.ensure_future(execute_run(run_id, work, login)), f"command run {run_id}")


async def execute_run(run_id: int, work: list[tuple[int, dict, list[str], list[str]]], credential: dict) -> str:
    """Read every host of a run (``(run host id, host, commands, refused)``),
    ``HOST_CONCURRENCY`` at once, store each as it ends, then close the run."""
    gate = asyncio.Semaphore(HOST_CONCURRENCY)

    async def one(run_host_id: int, host: dict, commands: list[str], refused: list[str]) -> None:
        async with gate:
            try:
                await db.start_command_run_host(run_host_id)
                status, error, outputs = await _read_host(host, credential, commands, refused)
                await db.finish_command_run_host(run_host_id, status, error, outputs)
            except Exception as exc:  # noqa: BLE001 - finish_command_run closes the host as failed
                LOGGER.warning("command run %s: host %s not stored: %s", run_id, host.get("id"), type(exc).__name__)

    beat = asyncio.ensure_future(_heartbeat(run_id))
    try:
        await asyncio.gather(*(one(*item) for item in work))
    finally:
        beat.cancel()
    return await db.finish_command_run(run_id)


async def sign_in(request: Request, credential_id: int | None) -> tuple[dict, bool]:
    """The credential a run of this request signs in with (the one chosen,
    else the default credential), and whether its use is deferred (it is not
    the caller's own; ``managed_targets``). 400 without one or when it cannot
    be read, 403 / 404 when the caller may not use it."""
    chosen = credential_id or state.AUTH_CONFIG.get("default_credential_id")
    if not chosen:
        raise HTTPException(400, "No credential configured - choose one, or set a default credential in Settings")
    session = credential_session(request)
    credential = await require_credential_access(chosen, session=session)
    try:
        device_login(credential)
    except RuntimeError as exc:
        # Written for the user by routes.crypto; holds no secret.
        raise HTTPException(400, f"Credential check failed: {exc}") from exc
    return credential, not session_owns_credential(session, credential)


def skip_reason(host: dict, commands: list[str], credential: dict, *, deferred: bool) -> str:
    """Why ``host`` is not contacted for ``commands``, or empty."""
    if not supports_cli(host.get("device_type")):
        return "This device type has no command line"
    if not get_driver(host.get("device_type")).show_commands.allowed:
        return "No show commands are allowed for this device type"
    if not commands:
        return "No command of this run is for this device type"
    return send_refusal(host, credential, deferred=deferred) or ""


async def require_run_slot() -> None:
    """429 while ``MAX_ACTIVE_RUNS`` runs users started are in progress."""
    if await db.count_active_command_runs() >= MAX_ACTIVE_RUNS:
        raise HTTPException(429, "Too many command runs are in progress; try again when one has finished")


def caller_name(request: Request) -> str:
    cookie = _get_session(request)
    return cookie["user"] if cookie else API_TOKEN_USER


@router.get("/catalog")
@scope_exempt("the allow lists built into the drivers")
async def get_catalog() -> dict:
    """The named sets and, per platform, the commands it allows."""
    return {"sets": [{"key": key, "label": label} for key, label in SET_LABELS.items()], "platforms": catalog()}


@router.get("")
@scoped("list")
async def list_runs(request: Request, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> list[dict]:
    """Newest first, counting only the devices the caller may read."""
    runs = await db.list_command_runs(limit=limit, offset=offset, group_ids=await readable_groups(request))
    return [await _named(request, run) for run in runs]


async def _named(request: Request, run: dict) -> dict:
    """``run`` without the name of a group the caller may not read (the
    devices they see in it have moved to another group since)."""
    if run.get("group_id") is not None and not (await request_scope(request)).can_read_group(run["group_id"]):
        run["group_id"] = run["group_name"] = None
    return run


@router.post("", status_code=202)
@scoped("hosts")
async def start_run(body: CommandRunCreate, request: Request) -> dict:
    """Start a run and answer its id; it goes on after the answer."""
    unknown = [key for key in body.sets if key not in SET_LABELS]
    if unknown:
        raise HTTPException(400, f"Unknown command set: {unknown[0][:40]!r}")
    sets = [key for key in SET_LABELS if key in body.sets]
    commands = _typed_commands(body.commands)
    if not sets and not commands:
        raise HTTPException(400, "Choose a command set or type at least one command")

    hosts = await target_hosts(request, host_ids=body.host_ids, group_id=body.group_id)
    plans = {int(h["id"]): plan_host(h.get("device_type") or "", sets, commands) for h in hosts}
    refused = [command for command in commands if all(command in plan[1] for plan in plans.values())]
    if refused:
        raise HTTPException(
            400,
            "Not on the allow list of any chosen device: " + ", ".join(repr(command) for command in refused),
        )

    credential, deferred = await sign_in(request, body.credential_id)
    rows, runnable = [], []
    for host in hosts:
        skip = skip_reason(host, plans[int(host["id"])][0], credential, deferred=deferred)
        rows.append({**host, "skip": skip})
        if not skip:
            runnable.append(host)
    if not runnable:
        raise HTTPException(400, f"No device left to run on: {rows[0]['skip']}")
    await require_run_slot()

    user = caller_name(request)
    run_id, run_hosts = await db.create_command_run(
        name=body.name.strip(),
        group_id=body.group_id,
        sets=sets,
        commands=commands,
        created_by=user,
        hosts=rows,
    )
    await _audit(
        "jobs",
        "command_run.start",
        user=user,
        detail=f"id={run_id} hosts={len(runnable)} skipped={len(rows) - len(runnable)} "
        f"sets={','.join(sets) or '-'} commands={'; '.join(commands) or '-'}",
        correlation_id=_corr_id(request),
    )
    work = [(run_hosts[int(h["id"])], h, *plans[int(h["id"])]) for h in runnable]
    launch(run_id, work, credential)
    return {"id": run_id, "status": "running", "hosts": len(runnable), "skipped": len(rows) - len(runnable)}


async def _require_run(request: Request, run_id: int) -> dict:
    run = await db.get_command_run(run_id, group_ids=await readable_groups(request))
    if run is None:
        raise HTTPException(404, RUN_NOT_FOUND)
    return await _named(request, run)


@router.get("/{run_id}")
@scoped("run")
async def get_run(run_id: int, request: Request) -> dict:
    """A run and the state of each of its devices, without output."""
    return await _require_run(request, run_id)


@router.get("/{run_id}/hosts/{run_host_id}")
@scoped("run")
async def get_run_host(run_id: int, run_host_id: int, request: Request) -> dict:
    """What one device answered, command by command."""
    host = await db.get_command_run_host(run_id, run_host_id=run_host_id, group_ids=await readable_groups(request))
    if host is None:
        raise HTTPException(404, RUN_HOST_NOT_FOUND)
    outputs = [
        {**output, "host_id": host["host_id"], "truncated": bool(output["truncated"])} for output in host["outputs"]
    ]
    await mask_config_rows(request, outputs, "output")
    return {**host, "outputs": outputs, "secrets_masked": any(output.get("secrets_masked") for output in outputs)}


def compare_results(base: list[dict], other: list[dict]) -> list[dict]:
    """The results of two runs side by side, a row per device and command:
    ``same``, ``changed``, ``only_base``, ``only_other`` (the other run did not
    send it) or ``not_compared`` (one of the two got no answer)."""
    later = {(row["host_id"], row["command"]): row for row in other}
    rows = []
    for row in base:
        match = later.pop((row["host_id"], row["command"]), None)
        if match is None:
            outcome = "only_base"
        elif row["status"] != "ok" or match["status"] != "ok":
            outcome = "not_compared"
        else:
            outcome = "same" if row["digest"] == match["digest"] else "changed"
        rows.append((row, outcome))
    rows += [(row, "only_other") for row in later.values()]
    return [
        {"host_id": row["host_id"], "hostname": row["hostname"], "command": row["command"], "result": outcome}
        for row, outcome in rows
    ]


@router.get("/{run_id}/compare/{other_id}")
@scoped("run")
async def compare_runs(run_id: int, other_id: int, request: Request) -> dict:
    """What differs from run ``run_id`` to run ``other_id``, without text."""
    base, other = await _require_run(request, run_id), await _require_run(request, other_id)
    readable = await readable_groups(request)
    rows = compare_results(
        await db.get_command_run_results(run_id, group_ids=readable),
        await db.get_command_run_results(other_id, group_ids=readable),
    )
    for run in (base, other):
        run.pop("hosts")
    return {"base": base, "other": other, "rows": rows}


@router.get("/{run_id}/compare/{other_id}/hosts/{host_id}")
@scoped("run")
async def compare_run_host(run_id: int, other_id: int, host_id: int, request: Request) -> dict:
    """The differences of one inventory device between two runs: a unified
    diff per command whose output changed."""
    readable = await readable_groups(request)
    base = await db.get_command_run_host(run_id, host_id=host_id, group_ids=readable)
    other = await db.get_command_run_host(other_id, host_id=host_id, group_ids=readable)
    if base is None or other is None:
        raise HTTPException(404, RUN_HOST_NOT_FOUND)
    later = {output["command"]: output for output in other["outputs"] if output["status"] == "ok"}
    diffs = []
    for output in base["outputs"]:
        match = later.get(output["command"])
        if output["status"] != "ok" or match is None or match["output"] == output["output"]:
            continue
        diff, added, removed = await compute_config_diff_async(
            output["output"] + "\n", match["output"] + "\n", f"run {run_id}", f"run {other_id}"
        )
        diffs.append(
            {"host_id": host_id, "command": output["command"], "diff": diff, "added": added, "removed": removed}
        )
    await mask_config_rows(request, diffs, "diff", keep_lines=True)
    return {
        "host_id": host_id,
        "hostname": other["hostname"],
        "diffs": diffs,
        "secrets_masked": any(diff.get("secrets_masked") for diff in diffs),
    }
