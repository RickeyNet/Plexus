"""Design checks: the API of the checks that compare several devices, and of
their exceptions (``/api/monitoring/design-checks``;
docs/superpowers/specs/2026-12-30-design-checks-design.md).

What a check may ask is ``netcontrol.design_checks``; storage is
``routes.db.design_checks``. This module saves, reads, changes, copies,
switches off and deletes checks, shows the devices a selection covers before
and after it is saved, and grants, changes and ends exceptions.

``POST .../{id}/run`` evaluates a check that compares the two ends of a link
(``netcontrol.design_links``), says what routing should look like
(``netcontrol.design_routing``), says what redundancy should look like
(``netcontrol.design_redundancy``) or says which traffic must pass and which
must never pass (``netcontrol.design_traffic``, judged by the path trace over
the whole map) on the stored data, with no session to any device, and stores
its results in one transaction; ``GET .../{id}/results`` reads them. The
other kinds are not evaluated yet.

Alerts: a check has one alert, with no inventory host, that names the check
and the devices that differ (``raise_alerts``, from the stored results:
after **Run now** and at every look of the schedule, so a restart between
storing and alerting, a suppression that ended and a maintenance window
that closed are all caught up with). Its text follows the devices as they
change, with no second notice; it is resolved when no subject fails any
more. A device under a suppression of the check's metric or in a
maintenance window that silences alerts is left out, and raises nothing
alone. A subject that is not read raises nothing unless the check has
``alert_not_read``, and one that failed when it was last read, or that no
run finds any more (kept as *No longer reported* for ``ABSENT_DAYS``),
keeps the alert open: missing data is not agreement.

Runs: ``design_check_loop`` evaluates the checks whose interval has passed,
one after the other, while monitoring is on, and **Run now** one of them.
Both go through ``_claimed_run``: an evaluation holds the check's claim in
the database and renews it while it goes on, so two servers on one database
run a check once per interval and never together, and a second **Run now**
is answered with the stored results. A server that stops partway stored
nothing (the results are one transaction, and only they move
``last_run_at``): its claim is no longer renewed and the check is run again
by whichever server looks next. A run opens no session to a device, so it
adds no load to one and needs no limit of its own; a reading older than the
check accepts (a device that stopped answering its collection) is *not
read*.

History: every change of a subject's result or difference is one row of
``design_check_history`` (``GET .../{id}/history``), written with the
results. A subject's ``differing_since`` is kept while it is not read, so
an outage does not move the time a device began to differ. Ended rows are
pruned by the monitoring retention pass (``retention_days``).

Around a change: ``evaluate_covering`` evaluates the checks that cover some
devices and returns their results without storing one, holding no claim and
raising no alert; a deployment and an upgrade campaign compare two such runs
(``netcontrol/routes/change_checks.py``).

Gated where the router is mounted: ``monitoring``, changes
``monitoring.write``. A design check sends nothing to a device, so it needs
no ``jobs`` right.

Object scope: a check covers devices by a filter, as a dynamic group does,
so a caller limited to some inventory groups may read the checks but not
add, change, copy or delete one, nor preview a selection, nor grant, change
or end an exception (``refuse_scoped``). Such a caller sees and counts only
the devices they may read, and an exception only when every device of its
subject is one of those, and a result only when every device of its subject
is. Such a caller cannot run a check.

A selection is ``{"all": true}``, the criteria of a dynamic group, or
``{"dynamic_group_id": n}``; it is checked by ``validate_filter`` and
resolved by ``resolve_hosts`` and ``resolve_group``, with no second way of
matching devices. A selection that names something since deleted matches no
device (``selection_deleted``), so a deletion never widens a check.

Two users on one check: every change sends the ``revision`` it was made
from, and one made from an older revision answers 409 with the check as it
is now. A change of the kind or its settings ends the check's exceptions,
and is refused with 409 and their number until it is sent again with
``end_exceptions``.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import routes.database as db
from fastapi import APIRouter, Body, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import netcontrol.routes.state as state
from netcontrol import (
    design_checks as dc,
    design_links as dl,
    design_redundancy as dn,
    design_routing as dr,
    design_traffic as dt,
)
from netcontrol.dynamic_groups import (
    DynamicGroupFilterError,
    member_rows,
    resolve_group,
    resolve_hosts,
    validate_filter,
)
from netcontrol.maintenance_schedule import suppression_matches
from netcontrol.object_scope import UNRESTRICTED, ObjectScope, group_filter, refuse_scoped, request_scope, scoped
from netcontrol.routes.shared import _audit, _corr_id, _session_user
from netcontrol.routes.topology_availability import deliver_alert
from netcontrol.service_status import iso_z, parse_utc
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.design_checks")

router = APIRouter(prefix="/api/monitoring/design-checks")

NOT_FOUND = "Design check not found"
EXCEPTION_NOT_FOUND = "Exception not found"
MAX_CHECKS = 200
DEVICES_MAX = 5000
MIN_INTERVAL_MINUTES, MAX_INTERVAL_MINUTES = 15, 10_080
EXCEPTION_MAX_DAYS = 365
EXCEPTION_KEPT_DAYS = 365
ENDS_SOON_DAYS = 14
# The schedule is looked at this often.
TICK_SECONDS = 60.0
# An evaluation renews its claim this often; one not renewed for
# CLAIM_SECONDS (its server stopped) is another evaluation's to take.
RENEW_SECONDS = 60.0
CLAIM_SECONDS = 300
# A check whose evaluation failed here is left alone this long.
RETRY_SECONDS = 900.0
HISTORY_MAX = 1000
# A subject that differed and that no run finds any more is kept this long.
ABSENT_DAYS = 7

NOTHING_TO_COMPARE = "Nothing to compare: the selection holds fewer than two devices now"
NO_DEVICE = "No device is covered now: {what} match none"


class DesignCheckBody(BaseModel):
    """``selection``: the devices compared. ``second_selection``: only for a
    kind that has one (``netcontrol.design_checks.SECOND_SELECTION``).
    ``interval_minutes`` 0: only by hand."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    enabled: bool = True
    kind: str = Field(max_length=30)
    params: dict[str, Any] = Field(default_factory=dict)
    selection: dict[str, Any]
    second_selection: dict[str, Any] | None = None
    max_age_hours: int = Field(default=48, ge=1, le=720)
    severity: str = Field(default="warning", pattern=r"^(info|warning|critical)$")
    interval_minutes: int = Field(default=60, ge=0, le=MAX_INTERVAL_MINUTES)
    # Devices that could not be read raise the check's alert too.
    alert_not_read: bool = False


class PreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(max_length=30)
    params: dict[str, Any] = Field(default_factory=dict)
    selection: dict[str, Any]
    second_selection: dict[str, Any] | None = None


class CopyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=100)


class ExceptionBody(BaseModel):
    """The failure accepted: the subject, the difference, why and until when."""

    model_config = ConfigDict(extra="forbid")

    subject_key: str = Field(min_length=1, max_length=300)
    difference_key: str = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=1, max_length=500)
    ends_at: datetime


class ExceptionChange(BaseModel):
    """Only the reason and the end date may change; another subject or
    difference is a new exception."""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)
    ends_at: datetime | None = None


# ── Selections ───────────────────────────────────────────────────────────────


async def _clean_selection(raw: object, field: str) -> dict[str, Any]:
    """A selection from a request, checked; 400 with what is wrong."""
    try:
        form = dc.selection_form(raw)
        assert isinstance(raw, dict)  # nosec B101 - selection_form raised otherwise
        if form == dc.ALL:
            return {"all": True}
        if form == dc.DYNAMIC_GROUP:
            if await db.get_dynamic_group(int(raw["dynamic_group_id"])) is None:
                raise ValueError("No such dynamic group")
            return {"dynamic_group_id": int(raw["dynamic_group_id"])}
        return await validate_filter(raw, UNRESTRICTED)
    except DynamicGroupFilterError as exc:
        problems = "; ".join(f"{key}: {text}" for key, text in sorted(exc.fields.items()))
        raise HTTPException(400, f"{field}: {problems or exc.message}") from exc
    except ValueError as exc:
        # Written for the user by netcontrol.design_checks.
        raise HTTPException(400, f"{field}: {exc}") from exc


async def resolve_selection(
    selection: dict[str, Any], scope: ObjectScope, *, hosts: list[dict] | None = None
) -> list[dict] | None:
    """The devices a stored selection covers now among those ``scope`` may
    read; None when it names a dynamic group, inventory group, tag, role or
    site that no longer exists (it then covers nothing). ``hosts``: the host
    rows to match, for a caller resolving many selections."""
    try:
        form = dc.selection_form(selection)
    except ValueError:
        return None
    if form == dc.ALL:
        return scope.filter_hosts(hosts if hosts is not None else await db.get_all_hosts())
    if form == dc.DYNAMIC_GROUP:
        if hosts is None:
            return await resolve_group(int(selection["dynamic_group_id"]), scope)
        group = await db.get_dynamic_group(int(selection["dynamic_group_id"]))
        return None if group is None else await resolve_hosts(group["filter"], scope, hosts=hosts)
    try:
        await validate_filter(selection, UNRESTRICTED)
    except DynamicGroupFilterError:
        return None
    return await resolve_hosts(selection, scope, hosts=hosts)


async def _covered(check: dict, scope: ObjectScope, hosts: list[dict] | None = None) -> dict[str, Any]:
    """The devices of a check's selections as ``scope`` may see them."""
    first = await resolve_selection(check["selection"], scope, hosts=hosts)
    second_raw = check.get("second_selection")
    second = await resolve_selection(second_raw, scope, hosts=hosts) if second_raw else None
    # The devices of a backup path, for the one kind that names them.
    backup_raw = (check.get("params") or {}).get("backup_via")
    backup = await resolve_selection(backup_raw, scope, hosts=hosts) if backup_raw else None
    deleted = first is None or (bool(second_raw) and second is None) or (bool(backup_raw) and backup is None)
    return {
        "first": first or [],
        "second": second if second_raw else None,
        "backup": (backup or []) if backup_raw else None,
        "deleted": deleted,
    }


async def _device_list(hosts: list[dict]) -> dict[str, Any]:
    return {"count": len(hosts), "hosts": await member_rows(hosts[:DEVICES_MAX]), "truncated": len(hosts) > DEVICES_MAX}


def _warnings(kind: str, covered: dict[str, Any]) -> list[str]:
    """What the selection as it resolves now cannot give. A warning, never a
    refusal: the devices may come later."""
    first, second = covered["first"], covered["second"]
    warnings = []
    if kind in dc.DEVICE_KINDS or kind in dc.INTENDED_KINDS or kind in dc.TRAFFIC_KINDS:
        if not first:
            warnings.append(NO_DEVICE.format(what="the devices checked"))
        if kind in dc.SECOND_SELECTION and not second:
            warnings.append(NO_DEVICE.format(what=dc.SECOND_SELECTION[kind]))
        if covered.get("backup") == []:
            warnings.append(NO_DEVICE.format(what="the devices of the backup path"))
    elif len(first) < 2:
        warnings.append(NOTHING_TO_COMPARE)
    return warnings


# ── Checks ───────────────────────────────────────────────────────────────────


def _payload(check: dict, covered: dict[str, Any]) -> dict[str, Any]:
    times = ("last_run_at", "created_at", "updated_at")
    shown = {key: iso_z(value) if key in times else value for key, value in check.items()}
    second = covered["second"]
    return {
        **shown,
        "alert_metric": dc.alert_metric(check["id"]),
        "selection_deleted": covered["deleted"],
        "device_count": len(covered["first"]),
        "second_device_count": None if second is None else len(second),
    }


async def _shown(check: dict, request: Request) -> dict[str, Any]:
    return _payload(check, await _covered(check, await request_scope(request)))


async def _stored(check_id: int, request: Request) -> dict[str, Any]:
    check = await db.get_design_check(check_id)
    if check is None:
        raise HTTPException(404, NOT_FOUND)
    return await _shown(check, request)


async def _found(check_id: int) -> dict:
    check = await db.get_design_check(int(check_id))
    if check is None:
        raise HTTPException(404, NOT_FOUND)
    return check


async def _checked_question(values: dict[str, Any]) -> dict[str, Any]:
    """The kind, settings and selections from a request, checked; 400 with
    what is wrong."""
    kind = values["kind"]
    try:
        params = dc.clean_params(kind, values["params"])
    except ValueError as exc:
        # Written for the user by netcontrol.design_checks.
        raise HTTPException(400, str(exc)) from exc
    if params.get("backup_via") is not None:
        params["backup_via"] = await _clean_selection(params["backup_via"], "params.backup_via")
    selection = await _clean_selection(values["selection"], "selection")
    second = values.get("second_selection")
    if kind in dc.SECOND_SELECTION:
        if second is None:
            raise HTTPException(400, f"second_selection: Choose {dc.SECOND_SELECTION[kind]}")
        second = await _clean_selection(second, "second_selection")
    elif second is not None:
        raise HTTPException(400, "second_selection: This kind has one selection of devices")
    try:
        dc.refuse_lone_device(kind, params, selection)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"kind": kind, "params": params, "selection": selection, "second_selection": second}


_QUESTION = ("kind", "params", "selection", "second_selection")


async def _checked(values: dict[str, Any], stored: dict[str, Any] | None = None) -> dict[str, Any]:
    """A check's fields from a request, checked; 400 with what is wrong.
    ``stored``: the check as saved; what it compares and on which devices is
    checked again only when it differs, so a check whose selection was
    deleted can still be renamed or switched off."""
    try:
        fields = DesignCheckBody.model_validate(values).model_dump()
    except ValidationError as exc:
        first = exc.errors()[0]
        raise HTTPException(400, f"{'.'.join(str(p) for p in first['loc'])}: {first['msg']}") from exc
    fields["name"] = " ".join(fields["name"].split())
    if not fields["name"]:
        raise HTTPException(400, "name: Type a name")
    fields["description"] = fields["description"].strip()
    if 0 < fields["interval_minutes"] < MIN_INTERVAL_MINUTES:
        raise HTTPException(
            400, f"interval_minutes: At least {MIN_INTERVAL_MINUTES} minutes, or 0 to run the check only by hand"
        )
    if stored is None or any(fields[name] != stored[name] for name in _QUESTION):
        fields.update(await _checked_question(fields))
    return fields


async def _all_hosts(checks: list[dict]) -> list[dict] | None:
    return await db.get_all_hosts() if checks else None


@router.get("")
@scoped("list")
async def list_checks(request: Request) -> list[dict]:
    """Every check, each with how many devices it covers now among those the
    caller may read, whether it is evaluated, and how many of its stored
    results fail, were not read, are excepted and pass (``counts``: as
    ``GET .../{id}/results`` counts them for the caller)."""
    checks = await db.list_design_checks()
    scope = await request_scope(request)
    # One read of the host table for every check, not one per check.
    hosts = await _all_hosts(checks)
    group_ids = (await group_filter(request)).get("group_ids")
    stored = await db.count_design_check_results(group_ids=group_ids) if checks else {}
    return [
        {
            **_payload(check, await _covered(check, scope, hosts)),
            "evaluated": check["kind"] in EVALUATED,
            "counts": {name: stored.get(int(check["id"]), {}).get(name, 0) for name in _RESULTS},
        }
        for check in checks
    ]


@router.post("/preview")
@scoped("refused")
async def preview_check(body: PreviewBody, request: Request) -> dict:
    """The devices a check not yet saved would cover now, with what is wrong
    with its kind, settings or selection. Stores nothing."""
    await refuse_scoped(request)
    question = await _checked_question(body.model_dump())
    covered = await _covered(question, UNRESTRICTED)
    second = covered["second"]
    return {
        **question,
        "devices": await _device_list(covered["first"]),
        "second_devices": None if second is None else await _device_list(second),
        "warnings": _warnings(question["kind"], covered),
    }


@router.post("", status_code=201)
@scoped("refused")
async def create_check(body: DesignCheckBody, request: Request) -> dict:
    await refuse_scoped(request)
    fields = await _checked(body.model_dump())
    if await db.count_design_checks() >= MAX_CHECKS:
        raise HTTPException(400, f"At most {MAX_CHECKS} design checks")
    user = _session_user(request)
    check_id = await db.create_design_check(fields, user)
    await _audit(
        "monitoring",
        "design_check.created",
        user=user,
        detail=f"id={check_id} name='{fields['name']}' kind={fields['kind']}",
        correlation_id=_corr_id(request),
    )
    stored = await _stored(check_id, request)
    return {**stored, "warnings": _warnings(fields["kind"], await _covered(fields, UNRESTRICTED))}


@router.get("/{check_id}")
@scoped("list")
async def get_check(check_id: int, request: Request) -> dict:
    return await _shown(await _found(check_id), request)


@router.get("/{check_id}/devices")
@scoped("list")
async def list_check_devices(check_id: int, request: Request) -> dict:
    """The devices the check covers now, among those the caller may read."""
    check = await _found(check_id)
    covered = await _covered(check, await request_scope(request))
    second = covered["second"]
    return {
        "id": check["id"],
        "selection_deleted": covered["deleted"],
        "devices": await _device_list(covered["first"]),
        "second_devices": None if second is None else await _device_list(second),
    }


async def _conflict(check_id: int, request: Request) -> HTTPException:
    """409 with the check as it is now; 404 when it is gone."""
    present = await _stored(check_id, request)
    return HTTPException(
        409,
        {
            "message": "Someone else changed this check. Look at it as it is now, then make your change again",
            "check": present,
        },
    )


@router.put("/{check_id}")
@scoped("refused")
async def update_check(check_id: int, request: Request, body: dict[str, Any] = Body(...)) -> dict:
    """Change the fields sent, from the ``revision`` sent. A change of the
    kind or its settings drops the results, resolves the alerts and ends the
    exceptions (``end_exceptions`` confirms that); switching the check on or
    off drops the results and resolves the alerts; another selection is
    applied at the next run; name, severity and schedule keep everything."""
    await refuse_scoped(request)
    current = await _found(check_id)
    sent = dict(body)
    revision, confirmed = sent.pop("revision", None), sent.pop("end_exceptions", False)
    if isinstance(revision, bool) or not isinstance(revision, int):
        raise HTTPException(400, "revision: Send the revision of the check the change was made from")
    if not isinstance(confirmed, bool):
        raise HTTPException(400, "end_exceptions: Must be true or false")
    if revision != current["revision"]:
        raise await _conflict(check_id, request)
    stored = {name: current[name] for name in DesignCheckBody.model_fields}
    fields = await _checked({**stored, **sent}, stored)

    def changed(*names: str) -> bool:
        return any(fields[name] != stored[name] for name in names)

    now, user = datetime.now(UTC), _session_user(request)
    if changed("kind", "params"):
        reset = "question"
        holding = await db.count_holding_design_check_exceptions(check_id, now)
        if holding and not confirmed:
            raise HTTPException(
                409,
                {
                    "message": f"This ends {holding} exception{'' if holding == 1 else 's'}",
                    "exceptions": holding,
                    "confirm_with": "end_exceptions",
                },
            )
    elif changed("enabled"):
        reset = "results"
    elif changed("selection", "second_selection", "max_age_hours"):
        reset = "due"
    else:
        reset = ""
    outcome = await db.update_design_check(check_id, fields, revision=revision, reset=reset, user=user, now=now)
    if outcome is None:
        raise await _conflict(check_id, request)
    resolved = 0
    if reset in ("question", "results"):
        reason = "auto-resolved (check changed)" if reset == "question" else "auto-resolved (check switched)"
        resolved = await db.resolve_alerts_of_metric(dc.ALERT_TYPE, dc.alert_metric(check_id), reason)
    await _audit(
        "monitoring",
        "design_check.updated",
        user=user,
        detail=(
            f"id={check_id} name='{fields['name']}' enabled={fields['enabled']} kind={fields['kind']} "
            f"exceptions_ended={outcome['exceptions_ended']}"
        ),
        correlation_id=_corr_id(request),
    )
    present = await _stored(check_id, request)
    return {**present, "exceptions_ended": outcome["exceptions_ended"], "alerts_resolved": resolved}


@router.post("/{check_id}/copy", status_code=201)
@scoped("refused")
async def copy_check(check_id: int, request: Request, body: CopyBody | None = None) -> dict:
    """A new check with the same kind, settings, selection, severity and
    schedule, switched off until someone has looked at it. Results and
    exceptions are not copied: they belong to the check they were made on."""
    await refuse_scoped(request)
    source = await _found(check_id)
    name = body.name if body is not None and body.name is not None else f"Copy of {source['name']}"
    fields = await _checked(
        {**{n: source[n] for n in DesignCheckBody.model_fields}, "name": name[:100], "enabled": False}
    )
    if await db.count_design_checks() >= MAX_CHECKS:
        raise HTTPException(400, f"At most {MAX_CHECKS} design checks")
    user = _session_user(request)
    new_id = await db.create_design_check(fields, user)
    await _audit(
        "monitoring",
        "design_check.copied",
        user=user,
        detail=f"id={new_id} name='{fields['name']}' from={check_id}",
        correlation_id=_corr_id(request),
    )
    return await _stored(new_id, request)


@router.delete("/{check_id}")
@scoped("refused")
async def delete_check(check_id: int, request: Request) -> dict:
    await refuse_scoped(request)
    current = await _found(check_id)
    if not await db.delete_design_check(check_id):
        raise HTTPException(404, NOT_FOUND)
    resolved = await db.resolve_alerts_of_metric(
        dc.ALERT_TYPE, dc.alert_metric(check_id), "auto-resolved (check deleted)"
    )
    await _audit(
        "monitoring",
        "design_check.deleted",
        user=_session_user(request),
        detail=f"id={check_id} name='{current['name']}'",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "alerts_resolved": resolved}


# ── Results ──────────────────────────────────────────────────────────────────

NOT_EVALUATED = "A check of this kind is not evaluated yet"
SWITCHED_OFF = "This check is switched off: switch it on to run it"
SELECTION_DELETED = "The selection of this check names something since deleted: choose the devices again"
NO_LINK = "Nothing to compare: no link between the devices of the selection is in the neighbor tables"
NO_ROUTING = "Nothing to compare: the devices of the selection share no session or network that this check reads"
NO_REDUNDANCY = "Nothing to compare: the devices of the selection report nothing that this check reads"
NO_TRAFFIC = "Nothing to compare: the devices chosen hold no pair of networks that this check traces between"
EVALUATED = (*dl.KINDS, *dr.KINDS, *dn.KINDS, *dt.KINDS)
_RESULTS = (dl.FAIL, dl.NOT_READ, dl.EXCEPTED, dl.PASS)


def _result_payload(row: dict) -> dict[str, Any]:
    values = row.get("values") or {}
    return {
        "subject_key": row["subject_key"],
        "subject_kind": row["subject_kind"],
        "host_ids": row["host_ids"],
        "result": row["result"],
        "summary": row["summary"],
        # What an exception for this failure names.
        "difference_key": values.get("difference") or "",
        "ends": values.get("ends") or [],
        # A traffic check's path: the devices the request and its replies cross.
        "path": values.get("path") or [],
        "reply_path": values.get("reply_path") or [],
        "to_confirm": bool(row.get("to_confirm")),
        # Since when no run finds the subject any more (kept as not read); None: it is found.
        "absent_since": iso_z(row.get("absent_since")),
        "checked_at": iso_z(row["checked_at"]),
        "status_since": iso_z(row["status_since"]),
        # Since when the subject differs, also through the time it was not read.
        "differing_since": iso_z(row.get("differing_since")),
    }


async def _results(check: dict, request: Request) -> dict[str, Any]:
    """The check's stored results as the caller may see them."""
    group_ids = (await group_filter(request)).get("group_ids")
    rows = [_result_payload(row) for row in await db.list_design_check_results(check["id"], group_ids=group_ids)]
    counts = {name: sum(1 for row in rows if row["result"] == name) for name in _RESULTS}
    return {
        "id": check["id"],
        "evaluated": check["kind"] in EVALUATED,
        "last_run_at": iso_z(check.get("last_run_at")),
        "counts": counts,
        "results": rows,
    }


@router.get("/{check_id}/results")
@scoped("list")
async def list_results(check_id: int, request: Request) -> dict:
    """The newest result of each subject, failures first. Each names both
    devices and ports and holds both values, or why one was not read. A
    caller limited to some inventory groups gets, and has counted, only the
    results whose devices are all theirs to read."""
    return await _results(await _found(check_id), request)


def _evaluate_links(
    check: dict, links: list[dict], selected: list[int], readings: dict[str, Any], now: datetime
) -> tuple[list[dict[str, Any]], bool]:
    """Blocking: the subjects of a link check and their results; whether
    subjects were left out as beyond the limit."""
    subjects = dl.link_subjects(links, selected, one_end=bool(check["params"].get("one_end")))
    cut = len(subjects) > dl.MAX_SUBJECTS
    data = {**readings, "ports": {host: dl.port_table(rows) for host, rows in readings["ports"].items()}}
    results = dl.evaluate(
        check["kind"],
        check["params"],
        subjects[: dl.MAX_SUBJECTS],
        data,
        now=now,
        max_age_hours=int(check["max_age_hours"]),
    )
    return results, cut


async def _run_links(check: dict, selected: list[int], hosts: list[dict], now: datetime) -> tuple[list[dict], bool]:
    """The results of a check that compares the two ends of a link, from the
    stored neighbor tables, port tables and routing state."""
    links = [link for link in await db.get_topology_links() if link.get("target_host_id") is not None]
    chosen = set(selected)
    ends = sorted(
        {
            int(link[side])
            for link in links
            if int(link["source_host_id"]) in chosen or int(link["target_host_id"]) in chosen
            for side in ("source_host_id", "target_host_id")
        }
    )
    capture = dl.CAPTURES.get(check["kind"])
    readings: dict[str, Any] = {
        "hosts": {int(host["id"]): host for host in hosts},
        "ports": {} if capture else await db.get_interface_inventory_for_hosts(ends),
        "states": await db.get_latest_routing_state_for_hosts(ends, [capture]) if capture else {},
        "vlans": await db.get_vlan_ids_for_hosts(ends) if check["params"].get("require_defined") else {},
    }
    return await asyncio.to_thread(_evaluate_links, check, links, selected, readings, now)


def _evaluate_routing(
    check: dict, selections: dict[str, list[int] | None], readings: dict[str, Any], now: datetime
) -> tuple[list[dict[str, Any]], bool]:
    """Blocking: the results of a routing check; whether results were left
    out as beyond the limit. The stored route tables are parsed here."""
    data = {**readings, "routes": dr.route_tables(readings["snapshots"], readings["hosts"])}
    results = dr.evaluate(
        check["kind"], check["params"], selections, data, now=now, max_age_hours=int(check["max_age_hours"])
    )
    return results[: dl.MAX_SUBJECTS], len(results) > dl.MAX_SUBJECTS


async def _run_routing(
    check: dict, covered: dict[str, Any], hosts: list[dict], now: datetime
) -> tuple[list[dict], bool]:
    """The results of a check of what routing should look like, from the
    stored routing state, route tables and interface addresses."""
    selections: dict[str, list[int] | None] = {
        name: None if covered[name] is None else [int(host["id"]) for host in covered[name]]
        for name in ("first", "second", "backup")
    }
    involved = sorted({host_id for chosen in selections.values() for host_id in chosen or ()})
    by_id = {int(host["id"]): host for host in hosts}
    routed = check["kind"] in dr.ROUTE_KINDS
    captures = dr.captures(check["kind"], check["params"])
    # A next hop may be any device: a path through the wrong one is named.
    addresses = await db.get_interface_addresses_for_hosts(sorted(by_id) if routed else involved)
    readings: dict[str, Any] = {
        "hosts": by_id,
        "states": await db.get_latest_routing_state_for_hosts(involved, captures) if captures else {},
        "addresses": {
            host_id: {str(row["address"]) for row in rows if row.get("address")} for host_id, rows in addresses.items()
        },
        "snapshots": await db.get_latest_route_snapshots_for_hosts(selections["first"] or []) if routed else {},
    }
    return await asyncio.to_thread(_evaluate_routing, check, selections, readings, now)


def _evaluate_redundancy(
    check: dict, selections: dict[str, list[int]], readings: dict[str, Any], now: datetime
) -> tuple[list[dict[str, Any]], bool]:
    """Blocking: the results of a redundancy check; whether results were
    left out as beyond the limit."""
    data = {**readings, "stp": dn.stp_roots(readings["stp_rows"])}
    results = dn.evaluate(
        check["kind"], check["params"], selections, data, now=now, max_age_hours=int(check["max_age_hours"])
    )
    return results[: dl.MAX_SUBJECTS], len(results) > dl.MAX_SUBJECTS


async def _run_redundancy(
    check: dict, covered: dict[str, Any], hosts: list[dict], now: datetime
) -> tuple[list[dict], bool]:
    """The results of a check of what redundancy should look like, from the
    stored gateway and pair state, spanning tree roots, neighbor tables and
    VLAN tables."""
    kind = check["kind"]
    selections = {name: [int(host["id"]) for host in covered[name] or []] for name in ("first", "second")}
    involved = sorted({host_id for chosen in selections.values() for host_id in chosen})
    captures = dn.captures(kind, check["params"])
    vlans = kind == "pair_alike" and "vlans" in (check["params"].get("compare") or [])
    readings: dict[str, Any] = {
        "hosts": {int(host["id"]): host for host in hosts},
        "states": await db.get_latest_routing_state_for_hosts(involved, captures) if captures else {},
        "vlans": await db.get_vlan_ids_for_hosts(involved) if vlans else {},
        "links": await db.get_topology_links() if kind == "linked_to" else [],
        "stp_rows": await db.get_stp_roots_for_hosts(involved) if kind == "root_in_set" else [],
    }
    return await asyncio.to_thread(_evaluate_redundancy, check, selections, readings, now)


async def _run_traffic(
    check: dict, covered: dict[str, Any], hosts: list[dict], now: datetime
) -> tuple[list[dict], bool]:
    """The results of a check of which traffic must pass or must never
    pass: one path trace per pair of networks, over the whole map as the
    path trace reads it (every group: a check is the installation's), from
    the stored route tables, configurations and source collections."""
    # Imported here: the module pulls in the topology and its routes.
    from netcontrol.routes.meraki_topology import _trace_sources, _tracer_of

    selections = {name: [int(host["id"]) for host in covered[name] or []] for name in ("first", "second")}
    sources = await _trace_sources()
    # Any device may be on a path, so the age of every device's readings is read.
    on_map = sorted(int(host_id) for host_id in sources["host_forwarding"])
    tables = await db.get_latest_route_snapshot_times_for_hosts(on_map)
    backups = await db.get_latest_config_backup_times_for_hosts(on_map)
    data: dict[str, Any] = {
        "hosts": {int(host["id"]): host for host in hosts},
        "read_at": {
            host_id: {"route table": tables.get(host_id), "configuration": backups.get(host_id)} for host_id in on_map
        },
    }
    make_tracer = _tracer_of(sources)

    def evaluate() -> tuple[list[dict[str, Any]], bool]:
        # Blocking: building the tracer indexes the whole map, and each pair is one walk of it.
        return dt.evaluate(
            check["kind"],
            check["params"],
            selections,
            data,
            make_tracer(),
            now=now,
            max_age_hours=int(check["max_age_hours"]),
        )

    return await asyncio.to_thread(evaluate)


# ── Runs ─────────────────────────────────────────────────────────────────────

RUNNING = "A run of this check is under way: these are the results stored before it"
STORED, CHANGED, DELETED = "stored", "changed", "deleted"

# Kept so that shutdown does not collect a task that renews a claim.
_tasks: set[asyncio.Future[Any]] = set()
# Checks whose evaluation failed in this process, and when (monotonic).
_failed: dict[int, float] = {}


async def _evaluate(check: dict, hosts: list[dict], now: datetime) -> tuple[list[dict], bool] | None:
    """The results of a check on the stored data and whether some were left
    out as beyond the limit. None: its selection names something deleted."""
    covered = await _covered(check, UNRESTRICTED, hosts)
    if covered["deleted"]:
        return None
    if check["kind"] in dr.KINDS:
        return await _run_routing(check, covered, hosts, now)
    if check["kind"] in dn.KINDS:
        return await _run_redundancy(check, covered, hosts, now)
    if check["kind"] in dt.KINDS:
        return await _run_traffic(check, covered, hosts, now)
    return await _run_links(check, [int(host["id"]) for host in covered["first"]], hosts, now)


async def _keeps_absent(check: dict, hosts: list[dict]) -> Callable[[list[int]], bool] | None:
    """Which subjects that differed stay, as not read, when a run no longer
    finds them (``db.store_design_check_results``): those whose devices are
    all still in the inventory and, but for a traffic check (its devices are
    those of a path, not of the selection), one of which the check still
    covers. None, every such subject is dropped, at the first run after the
    selection or the oldest reading accepted was changed (``last_run_at`` is
    empty then): that run asks about other devices."""
    if check.get("last_run_at") is None:
        return None
    known = {int(host["id"]) for host in hosts}
    covered = await _covered(check, UNRESTRICTED, hosts)
    chosen = {int(host["id"]) for name in ("first", "second") for host in covered[name] or []}
    any_device = check["kind"] in dt.KINDS

    def keep(host_ids: list[int]) -> bool:
        devices = [host_id for host_id in host_ids if host_id > 0]
        return all(host_id in known for host_id in devices) and (any_device or any(d in chosen for d in devices))

    return keep


async def evaluate_covering(
    host_ids: set[int], now: datetime, *, keep: dict[int, set[str]] | None = None
) -> tuple[dict[int, dict[str, Any]], dict[int, str]]:
    """The results, on the stored data, of the checks that cover
    ``host_ids``: those switched on whose selections hold one of them, whose
    stored results name one of them (a traffic check's devices are those of
    a path) or that ``keep`` names. Nothing is stored and no claim is held:
    the check's own results, history and alert are left as they are.

    Returns check id -> ``check`` (the row), ``results`` (those that name
    one of ``host_ids``, or whose subject ``keep`` lists for the check) and
    ``accepted`` (the subject and difference of each exception that holds),
    and the names of the inventory devices. A check whose selection names
    something deleted, or whose evaluation fails, is left out."""
    hosts = await db.get_all_hosts()
    names = {int(host["id"]): str(host.get("hostname") or "") for host in hosts}
    found: dict[int, dict[str, Any]] = {}
    for check in await db.list_design_checks():
        check_id = int(check["id"])
        if not check["enabled"] or check["kind"] not in EVALUATED:
            continue
        kept = (keep or {}).get(check_id)
        try:
            covered = await _covered(check, UNRESTRICTED, hosts)
            if covered["deleted"]:
                continue
            chosen = {int(host["id"]) for name in ("first", "second", "backup") for host in covered[name] or []}
            if kept is None and not chosen & host_ids:
                stored = await db.list_design_check_results(check_id)
                if not any(host_ids.intersection(row["host_ids"]) for row in stored):
                    continue
            evaluated = await _evaluate(check, hosts, now)
            if evaluated is None:
                continue
            exceptions = await db.list_design_check_exceptions(check_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one check never stops the others, nor the change
            LOGGER.warning(
                "design check %s: not evaluated around a change: %s", check_id, redact_value(type(exc).__name__)
            )
            continue
        found[check_id] = {
            "check": check,
            "results": [
                result
                for result in evaluated[0]
                if host_ids.intersection(result["host_ids"]) or str(result["subject_key"]) in (kept or ())
            ],
            "accepted": {
                (str(row["subject_key"]), str(row["difference_key"]))
                for row in exceptions
                if row.get("ended_at") is None and (parse_utc(row.get("ends_at")) or now) > now
            },
        }
    return found, names


# ── Alerts ───────────────────────────────────────────────────────────────────

RESOLVED = "auto-resolved"
# Not a recovery: what differed is no longer compared, or is accepted.
RESOLVED_QUIETLY = "auto-resolved (no longer compared)"
RESOLVED_GONE = "auto-resolved (check switched off or deleted)"


async def raise_alerts(check_id: int | None = None) -> dict[str, int]:
    """One alert pass, from the stored results: of every check, or of
    ``check_id`` only. A check that is switched on has one alert
    (``dc.alert_key``), with no inventory host:

    - raised, with the check's severity, when a subject fails, or is not
      read and the check asks for that; it names the check and the devices
      (``dc.alert_message``). A device under a suppression of the check's
      metric, or in a maintenance window that silences alerts, is left out,
      and raises nothing alone;
    - brought up to date, with no notice, when the devices change;
    - resolved when nothing fails any more: with a recovery notice when a
      subject was read and agrees, without one when what differed is no
      longer compared or is accepted by an exception;
    - left as it is while a subject that failed is not read, is no longer
      reported or is silenced.

    An open alert of a check that is switched off or gone is resolved with
    no notice (a server that stopped between the change and the resolve).
    Nothing is kept in memory, so a restart between storing results and
    alerting is repaired by the next pass, and two servers that pass
    together raise one alert (one open alert per key). One check that fails
    does not stop the others. Returns how many alerts were ``raised``,
    ``updated`` and ``resolved``."""
    counts = {"raised": 0, "updated": 0, "resolved": 0}
    if check_id is None:
        checks = {int(check["id"]): check for check in await db.list_design_checks()}
    else:
        one = await db.get_design_check(int(check_id))
        checks = {int(one["id"]): one} if one else {}
    open_keys = set(await db.list_open_monitoring_alert_keys(None, alert_type=dc.ALERT_TYPE, include_held=True))
    by_check: dict[int, list[dict]] = {}
    for row in await db.list_design_check_alert_rows(check_id):
        by_check.setdefault(int(row["check_id"]), []).append(row)
    switched_on = {dc.alert_key(known): check for known, check in checks.items() if check["enabled"]}
    if check_id is None:
        for key in open_keys - set(switched_on):
            counts["resolved"] += bool(await db.resolve_monitoring_alerts(key, RESOLVED_GONE, notify=False))
    suppressions: list[dict] = []
    hosts: dict[int, dict] = {}
    if by_check:
        suppressions = await db.get_active_alert_suppressions()
        hosts = {int(host["id"]): host for host in await db.get_all_hosts()}
    names = {host_id: str(host.get("hostname") or "") for host_id, host in hosts.items()}
    for key, check in switched_on.items():
        metric = dc.alert_metric(check["id"])

        def quiet(host_id: int, metric: str = metric) -> bool:
            group_id = (hosts.get(host_id) or {}).get("group_id")
            return suppression_matches(suppressions, host_id, metric, group_id)

        try:
            decision = dc.alert_decision(
                by_check.get(int(check["id"]), []), alert_not_read=bool(check.get("alert_not_read")), quiet=quiet
            )
            if decision["raise"]:
                message = dc.alert_message(check["name"], decision, names)
                value = float(len(decision["differing"]) + len(decision["unread"]))
                if key in open_keys:
                    counts["updated"] += bool(await db.update_open_alert_text(key, message, value))
                    continue
                await deliver_alert(
                    host_id=None,
                    name=check["name"],
                    alert_type=dc.ALERT_TYPE,
                    metric=metric,
                    message=message,
                    severity=check["severity"],
                    dedup_key=key,
                    value=value,
                    hold_acknowledged=True,
                    subject_kind=dc.ALERT_SUBJECT_KIND,
                    subject_ref=str(check["id"]),
                    subject_name=check["name"],
                )
                counts["raised"] += 1
            elif key in open_keys and not decision["hold"]:
                if decision["agree"]:
                    closed = await db.resolve_monitoring_alerts(key, RESOLVED)
                else:
                    closed = await db.resolve_monitoring_alerts(key, RESOLVED_QUIETLY, notify=False)
                counts["resolved"] += bool(closed)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one check never stops the others
            LOGGER.warning("design check %s: alert pass failed: %s", check["id"], redact_value(type(exc).__name__))
    return counts


async def _alerts_after_run(check_id: int) -> None:
    """The alert pass of one check after its results were stored. A failure
    is logged, never the run's: the schedule's next look passes again."""
    try:
        await raise_alerts(check_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the results are stored; the next pass alerts
        LOGGER.warning("design check %s: alert pass failed: %s", check_id, redact_value(type(exc).__name__))


async def _renew(check_id: int, claim: str) -> None:
    """Say every ``RENEW_SECONDS`` that the evaluation still goes on."""
    while True:
        await asyncio.sleep(RENEW_SECONDS)
        try:
            await db.renew_design_check_claim(check_id, claim, datetime.now(UTC))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - tried again at the next turn
            LOGGER.warning("design check %s: claim not renewed: %s", check_id, redact_value(type(exc).__name__))


async def _claimed_run(check: dict, claim: str) -> tuple[str, list[dict], bool]:
    """Evaluate a check whose ``claim`` the caller took, store its results
    and give the claim up, also when the evaluation fails. Returns
    ``STORED``, ``CHANGED`` (the check was changed, switched off or deleted
    meanwhile: nothing stored) or ``DELETED`` (its selection names something
    deleted: nothing evaluated), with the results and whether some were left
    out."""
    renewal = supervise_task(
        asyncio.ensure_future(_renew(check["id"], claim)), f"design check {check['id']} claim", group=_tasks
    )
    try:
        now = datetime.now(UTC)
        hosts = await db.get_all_hosts()
        evaluated = await _evaluate(check, hosts, now)
        if evaluated is None:
            return DELETED, [], False
        results, cut = evaluated
        stored = await db.store_design_check_results(
            check["id"],
            results,
            revision=check["revision"],
            now=now,
            keep_absent=await _keeps_absent(check, hosts),
            forget_before=now - timedelta(days=ABSENT_DAYS),
        )
        if stored is None:
            return CHANGED, results, cut
        return STORED, results, cut
    finally:
        renewal.cancel()
        await db.release_design_check_claim(check["id"], claim)


def _stale_before(now: datetime) -> datetime:
    return now - timedelta(seconds=CLAIM_SECONDS)


async def run_due_checks() -> list[int]:
    """One pass of the schedule: claim the checks whose interval has passed,
    one at a time, and evaluate each on the stored data. Returns the ids of
    those whose results were stored. A check another server holds is left to
    it; one that fails is logged, left alone for ``RETRY_SECONDS`` here and
    does not stop the others; one whose selection names something deleted
    keeps its results and is looked at again after its interval."""
    started = time.monotonic()
    for known in [check_id for check_id, at in _failed.items() if started - at >= RETRY_SECONDS]:
        del _failed[known]
    stored: list[int] = []
    handled: set[int] = set()
    while True:
        now, claim = datetime.now(UTC), uuid4().hex
        due = await db.claim_due_design_checks(
            now,
            claim=claim,
            stale_before=_stale_before(now),
            kinds=EVALUATED,
            exclude_ids=handled | set(_failed),
            limit=1,
        )
        if not due:
            return stored
        check = due[0]
        handled.add(int(check["id"]))
        try:
            outcome, _results_of, _cut = await _claimed_run(check, claim)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one check never stops the others
            _failed[int(check["id"])] = time.monotonic()
            LOGGER.warning("design check %s: scheduled run failed: %s", check["id"], redact_value(type(exc).__name__))
            continue
        if outcome == STORED:
            stored.append(int(check["id"]))
        elif outcome == DELETED:
            await db.skip_design_check_run(check["id"], revision=check["revision"], now=now)


async def design_check_loop() -> None:
    """Background loop: evaluate the due design checks while monitoring is enabled."""
    while True:
        try:
            await asyncio.sleep(TICK_SECONDS + random.uniform(0, 1))  # nosec B311 - spreads the servers, no secret
            if state.MONITORING_CONFIG.get("enabled"):
                await run_due_checks()
                # Also for the checks not due: a suppression or a window may have ended.
                await raise_alerts()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop never dies
            LOGGER.warning("design check scheduler failure: %s", redact_value(type(exc).__name__))
            await asyncio.sleep(30)


@router.post("/{check_id}/run")
@scoped("refused")
async def run_check(check_id: int, request: Request) -> dict:
    """Evaluate the check now on the stored data and store its results. It
    collects nothing: every value is as old as its ``read_at``. A check
    changed while it was evaluated stores nothing and answers 409. While
    another run of the check is under way, here or on another server, this
    one evaluates nothing and answers the stored results with ``running``."""
    await refuse_scoped(request)
    check = await _found(check_id)
    if check["kind"] not in EVALUATED:
        raise HTTPException(409, NOT_EVALUATED)
    if not check["enabled"]:
        raise HTTPException(409, SWITCHED_OFF)
    now, claim = datetime.now(UTC), uuid4().hex
    if not await db.claim_design_check(check_id, claim=claim, now=now, stale_before=_stale_before(now)):
        shown = await _results(await _found(check_id), request)
        return {**shown, "cut_short": False, "running": True, "warnings": [RUNNING]}
    outcome, results, cut = await _claimed_run(check, claim)
    if outcome == DELETED:
        raise HTTPException(409, SELECTION_DELETED)
    if outcome == CHANGED:
        raise await _conflict(check_id, request)
    _failed.pop(int(check_id), None)
    await _alerts_after_run(int(check_id))
    await _audit(
        "monitoring",
        "design_check.run",
        user=_session_user(request),
        detail=f"id={check['id']} subjects={len(results)}",
        correlation_id=_corr_id(request),
    )
    shown = await _results(await _found(check_id), request)
    nothing = (
        NO_ROUTING
        if check["kind"] in dr.KINDS
        else NO_REDUNDANCY
        if check["kind"] in dn.KINDS
        else NO_TRAFFIC
        if check["kind"] in dt.KINDS
        else NO_LINK
    )
    warnings = [] if results else [nothing]
    return {**shown, "cut_short": cut, "running": False, "warnings": warnings}


# ── History ──────────────────────────────────────────────────────────────────

_DIFFERS = (dl.FAIL, dl.EXCEPTED)


def _history_payload(row: dict) -> dict[str, Any]:
    return {
        "subject_key": row["subject_key"],
        "subject_kind": row["subject_kind"],
        "host_ids": row["host_ids"],
        "result": row["result"],
        "summary": row["summary"],
        "difference_key": row["difference_key"],
        "began_at": iso_z(row["began_at"]),
        # None: the subject still has this result.
        "ended_at": iso_z(row.get("ended_at")),
        "differing_since": iso_z(row.get("differing_since")),
    }


def differing_devices(results: list[dict], names: dict[int, str]) -> list[dict[str, Any]]:
    """Per device, since when it differs: the earliest ``differing_since``
    of the stored results that involve it and differ, or differed when they
    were last read (``not_read`` is True when none of them can be read
    now). ``results`` as ``_result_payload`` gives them; the device that
    began to differ first comes first."""
    devices: dict[int, dict[str, Any]] = {}
    for row in results:
        since = row.get("differing_since")
        if not since:
            continue
        for host_id in row["host_ids"]:
            device = devices.setdefault(
                int(host_id),
                {"host_id": int(host_id), "device": names.get(int(host_id), ""), "since": since, "subjects": 0},
            )
            device["since"] = min(device["since"], since)
            device["subjects"] += 1
            device["not_read"] = device.get("not_read", True) and row["result"] not in _DIFFERS
    return sorted(devices.values(), key=lambda device: (device["since"], device["host_id"]))


@router.get("/{check_id}/history")
@scoped("list")
async def list_history(
    check_id: int,
    request: Request,
    host_id: int | None = Query(None, ge=1),
    limit: int = Query(200, ge=1, le=HISTORY_MAX),
) -> dict:
    """What each subject's result was and when: one row per stretch of time
    a subject held one result with one difference, the newest first
    (``host_id``: the subjects that involve that device), and ``devices``:
    since when each device differs now. A caller limited to some inventory
    groups gets only the rows and devices of subjects whose devices are all
    theirs to read."""
    check = await _found(check_id)
    group_ids = (await group_filter(request)).get("group_ids")
    rows = await db.list_design_check_history(check["id"], group_ids=group_ids, host_id=host_id, limit=limit)
    results = [_result_payload(row) for row in await db.list_design_check_results(check["id"], group_ids=group_ids)]
    if host_id is not None:
        results = [row for row in results if host_id in row["host_ids"]]
    involved = {int(i) for row in results if row["differing_since"] for i in row["host_ids"]}
    names = {
        int(host["id"]): str(host.get("hostname") or "")
        for host in (await db.get_all_hosts() if involved else [])
        if int(host["id"]) in involved
    }
    return {
        "id": check["id"],
        "last_run_at": iso_z(check.get("last_run_at")),
        "devices": differing_devices(results, names),
        "history": [_history_payload(row) for row in rows],
    }


# ── Exceptions ───────────────────────────────────────────────────────────────


def _exception_payload(row: dict, now: datetime) -> dict[str, Any]:
    ends_at = parse_utc(row["ends_at"])
    holds = row.get("ended_at") is None and ends_at is not None and ends_at > now
    return {
        **{key: row[key] for key in ("id", "check_id", "subject_key", "difference_key", "reason", "granted_by")},
        "ends_at": iso_z(row["ends_at"]),
        "granted_at": iso_z(row["granted_at"]),
        # One that ran out ended at its end date, by nobody.
        "ended_at": iso_z(row.get("ended_at")) or (None if holds else iso_z(row["ends_at"])),
        "ended_by": row.get("ended_by") or "",
        "holds": holds,
        "ends_soon": bool(holds and ends_at is not None and ends_at - now <= timedelta(days=ENDS_SOON_DAYS)),
    }


def _end_date(ends_at: datetime, now: datetime) -> datetime:
    """An end date from a request (no zone: UTC), checked; 400 otherwise."""
    moment = ends_at.replace(tzinfo=UTC) if ends_at.tzinfo is None else ends_at.astimezone(UTC)
    if moment <= now:
        raise HTTPException(400, "ends_at: The end date must be ahead")
    if moment > now + timedelta(days=EXCEPTION_MAX_DAYS):
        raise HTTPException(
            400, f"ends_at: At most {EXCEPTION_MAX_DAYS} days ahead; there is no exception without an end"
        )
    return moment


def _reason(raw: str) -> str:
    reason = " ".join(raw.split())
    if not reason:
        raise HTTPException(400, "reason: Say why this failure is accepted")
    return reason


@router.get("/{check_id}/exceptions")
@scoped("list")
async def list_exceptions(check_id: int, request: Request) -> list[dict]:
    """The check's exceptions, those that hold first. A caller limited to
    some inventory groups gets those whose subject has no hidden device."""
    await _found(check_id)
    rows = await db.list_design_check_exceptions(check_id, group_ids=(await group_filter(request)).get("group_ids"))
    now = datetime.now(UTC)
    return [_exception_payload(row, now) for row in rows]


@router.post("/{check_id}/exceptions", status_code=201)
@scoped("refused")
async def grant_exception(check_id: int, body: ExceptionBody, request: Request) -> dict:
    """Accept one failure of one subject until a date. 409, with the
    exception that holds, when this subject and difference has one; 404 when
    the check was deleted meanwhile."""
    await refuse_scoped(request)
    await _found(check_id)
    now, user = datetime.now(UTC), _session_user(request)
    subject, difference = body.subject_key.strip(), body.difference_key.strip()
    if not subject or not difference:
        raise HTTPException(400, "subject_key and difference_key: Name the subject and the difference accepted")
    reason, ends_at = _reason(body.reason), _end_date(body.ends_at, now)
    row = await db.create_design_check_exception(
        check_id, subject_key=subject, difference_key=difference, reason=reason, ends_at=ends_at, user=user, now=now
    )
    if row is None:
        holding = await db.holding_design_check_exception(check_id, subject, difference, now)
        if holding is None:
            # Deleted between the look and the grant.
            await _found(check_id)
            raise HTTPException(409, "This exception could not be granted now; try again")
        raise HTTPException(
            409,
            {
                "message": "This difference on this subject already has an exception",
                "exception": _exception_payload(holding, now),
            },
        )
    await db.prune_design_check_exceptions(now - timedelta(days=EXCEPTION_KEPT_DAYS))
    await _audit(
        "monitoring",
        "design_check.exception_granted",
        user=user,
        detail=(
            f"check={check_id} id={row['id']} subject='{subject}' difference='{difference}' "
            f"reason='{reason}' ends_at={iso_z(ends_at)}"
        ),
        correlation_id=_corr_id(request),
    )
    return _exception_payload(row, now)


async def _held(check_id: int, exception_id: int, now: datetime) -> dict:
    """The exception, which must hold; 404 for none, 409 for one that ended."""
    await _found(check_id)
    row = await db.get_design_check_exception(check_id, exception_id)
    if row is None:
        raise HTTPException(404, EXCEPTION_NOT_FOUND)
    if not _exception_payload(row, now)["holds"]:
        raise HTTPException(409, "This exception has ended. Grant a new one")
    return row


@router.put("/{check_id}/exceptions/{exception_id}")
@scoped("refused")
async def change_exception(check_id: int, exception_id: int, body: ExceptionChange, request: Request) -> dict:
    """Change the reason, the end date or both of an exception that holds."""
    await refuse_scoped(request)
    now = datetime.now(UTC)
    old = await _held(check_id, exception_id, now)
    if body.reason is None and body.ends_at is None:
        raise HTTPException(400, "Send a reason, an end date or both")
    old_ends = parse_utc(old["ends_at"])
    assert old_ends is not None  # nosec B101 - the column is NOT NULL
    reason = _reason(body.reason) if body.reason is not None else old["reason"]
    ends_at = _end_date(body.ends_at, now) if body.ends_at is not None else old_ends
    row = await db.update_design_check_exception(check_id, exception_id, reason=reason, ends_at=ends_at, now=now)
    if row is None:
        raise HTTPException(409, "This exception has ended. Grant a new one")
    await _audit(
        "monitoring",
        "design_check.exception_changed",
        user=_session_user(request),
        detail=(
            f"check={check_id} id={exception_id} reason='{old['reason']}' -> '{reason}' "
            f"ends_at={iso_z(old_ends)} -> {iso_z(ends_at)}"
        ),
        correlation_id=_corr_id(request),
    )
    return _exception_payload(row, now)


@router.delete("/{check_id}/exceptions/{exception_id}")
@scoped("refused")
async def end_exception(check_id: int, exception_id: int, request: Request) -> dict:
    """End an exception early. It is kept, ended, as the record of who
    accepted what."""
    await refuse_scoped(request)
    now, user = datetime.now(UTC), _session_user(request)
    old = await _held(check_id, exception_id, now)
    row = await db.end_design_check_exception(check_id, exception_id, user=user, now=now)
    if row is None:
        raise HTTPException(409, "This exception has ended. Grant a new one")
    await _audit(
        "monitoring",
        "design_check.exception_ended",
        user=user,
        detail=(
            f"check={check_id} id={exception_id} subject='{old['subject_key']}' "
            f"difference='{old['difference_key']}' ends_at={iso_z(old['ends_at'])} -> ended {iso_z(now)}"
        ),
        correlation_id=_corr_id(request),
    )
    return _exception_payload(row, now)
