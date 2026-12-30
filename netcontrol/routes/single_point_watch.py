"""The watch over the single points of failure: an alert when a device, a
link or a circuit that had a backup has lost it, resolved when the backup is
back, and the acceptance of a known single point with a reason. The check
itself is ``netcontrol.single_points``, its run
``netcontrol.routes.single_points``, the rows ``routes.db.single_points``
(table ``single_point_states``).

After a run, ``judge`` compares what the run decided of each element
(``single_points.verdicts``) with what the last run decided:

- **Seen for the first time**: kept as it is. A single point found then is a
  known one and raises nothing: Plexus never saw it with a backup.
- **Redundant before, a single point now**: it lost its backup. One alert
  (``single_point``, a warning), on the inventory host for a device that is
  one, else with no host.
- **A single point before, redundant now**: the backup is back. Its alert
  resolves and an acceptance of it ends.
- **Accepted**: no alert while it stays a single point.

A run with missing data raises and resolves nothing it cannot show
(``decide``):

- an element the run could not decide or did not reach keeps its state
- an element the run no longer lists keeps its state and its alert; after
  ``FORGET_DAYS`` without it the row goes and its alert is closed quietly
- a loss seen in the run where elements went missing from the map is held
  (``suspect``) until the next run shows it again: a collection that failed
  once takes links off the map and makes what is left look alone
- a backup counts as back only in a complete run (``restores``) with
  working saved paths. A broken trace can hide the dependencies beyond
  the break, so ``verdicts`` withholds redundant results in that case
- a run that did not check services or circuits is not judged at all

``decide`` is pure; ``judge`` reads and writes the rows and the alerts.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import HTTPException

from netcontrol import single_points
from netcontrol.routes.shared import _audit, _corr_id, _session_user, caller_features
from netcontrol.routes.topology_availability import alert_suppressed, deliver_alert
from netcontrol.telemetry import configure_logging

__all__ = [
    "ALERT_TYPE",
    "FORGET_DAYS",
    "METRIC",
    "REASON_MAX",
    "SUBJECT_KIND",
    "Step",
    "accept",
    "decide",
    "dedup_key",
    "judge",
    "marks",
    "unaccept",
]

LOGGER = configure_logging("plexus.single_points")

ALERT_TYPE = METRIC = "single_point"
# The subject of the alert (``db.ALERT_SUBJECT_KINDS``); its ref is ``<kind>:<ref>``.
SUBJECT_KIND = "single_point"
# An element the check no longer lists is forgotten after this many days.
FORGET_DAYS = 7
REASON_MAX = 500
RAISE, RESOLVE, CLOSE = "raise", "resolve", "close"
_KINDS = {single_points.DEVICE: "Device", single_points.LINK: "Link", single_points.CIRCUIT: "Circuit"}
NOT_LISTED = "The newest check does not list this as a single point of failure."
NOT_ACCEPTED = "This single point of failure is not accepted."

Key = tuple[str, str]


def dedup_key(kind: str, ref: str) -> str:
    return f"{ALERT_TYPE}:{kind}:{ref}"


@dataclass
class Step:
    """One row to write after a run and what to do about its alert:
    ``RAISE`` it, ``RESOLVE`` it (the backup is back) or ``CLOSE`` it with
    no notice (accepted, or forgotten). ``restored``: its acceptance ends.
    ``forget``: the row is deleted."""

    row: dict[str, Any]
    action: str = ""
    restored: bool = False
    forget: bool = False


def _time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def decide(
    known: Mapping[Key, Mapping[str, Any]], verdicts: Iterable[Mapping[str, Any]], *, now: datetime, restores: bool
) -> list[Step]:
    """What changes after a run. ``known``: the stored rows by ``(kind,
    ref)``. ``verdicts``: ``single_points.verdicts`` of the run.
    ``restores``: the run may show that a backup is back (it ended by itself
    and traced every saved path it could). Only rows that change, or whose
    alert needs something, are returned."""
    found = list(verdicts)
    listed = {(str(v["kind"]), str(v["ref"])) for v in found}
    # Something the last run listed is not on the map now: a link or a device may only be unread.
    missing = any(key not in listed and not row.get("absent_since") for key, row in known.items())
    steps: list[Step] = []
    for verdict in found:
        key = (str(verdict["kind"]), str(verdict["ref"]))
        status = verdict["status"]
        prior = known.get(key)
        if prior is None:
            if status in (single_points.SINGLE_POINT, single_points.REDUNDANT):
                steps.append(
                    Step(
                        {
                            "kind": key[0],
                            "ref": key[1],
                            "label": verdict["label"],
                            "state": status,
                            "lost": False,
                            "suspect": False,
                            "alerted": False,
                            "host_id": verdict.get("host_id"),
                            "summary": verdict["summary"] if status == single_points.SINGLE_POINT else "",
                            "changed_at": now,
                            "absent_since": None,
                        }
                    )
                )
            continue
        row = dict(prior)
        row.update(label=verdict["label"], host_id=verdict.get("host_id"), absent_since=None)
        step = Step(row)
        if status == single_points.SINGLE_POINT:
            row["summary"] = verdict["summary"]
            if prior["state"] == single_points.REDUNDANT:
                if missing and not prior.get("suspect"):
                    row["suspect"] = True
                else:
                    row.update(state=single_points.SINGLE_POINT, lost=True, suspect=False, changed_at=now)
            if row["state"] == single_points.SINGLE_POINT and row.get("lost"):
                if row.get("accepted_reason"):
                    step.action = CLOSE if row.get("alerted") else ""
                elif not row.get("alerted"):
                    step.action = RAISE
        elif status == single_points.REDUNDANT:
            if prior["state"] == single_points.SINGLE_POINT:
                if restores:
                    row.update(state=single_points.REDUNDANT, lost=False, suspect=False, summary="", changed_at=now)
                    step.restored = True
                    step.action = RESOLVE if prior.get("alerted") else ""
            else:
                row["suspect"] = False
        if step.action or step.restored or row != dict(prior):
            steps.append(step)
    for key, prior in known.items():
        if key in listed:
            continue
        since = _time(prior.get("absent_since"))
        if since is None:
            steps.append(Step({**prior, "absent_since": now}))
        elif restores and now - since > timedelta(days=FORGET_DAYS):
            steps.append(Step(dict(prior), action=CLOSE if prior.get("alerted") else "", forget=True))
    return steps


async def _raise(row: Mapping[str, Any]) -> bool:
    """Raise the alert of an element that lost its backup. False when a
    suppression holds it back: a later run raises it."""
    host = await db.get_host(int(row["host_id"])) if row.get("host_id") else None
    if await alert_suppressed(host, METRIC):
        return False
    kind = _KINDS.get(str(row["kind"]), "Element")
    await deliver_alert(
        host_id=host["id"] if host else None,
        name=str(row["label"]),
        alert_type=ALERT_TYPE,
        metric=METRIC,
        message=f"{kind} {row['label']} no longer has a backup. {row.get('summary') or ''}".strip(),
        severity="warning",
        dedup_key=dedup_key(str(row["kind"]), str(row["ref"])),
        subject_kind=SUBJECT_KIND,
        subject_ref=f"{row['kind']}:{row['ref']}",
        subject_name=str(row["label"]),
    )
    return True


async def judge(verdicts: list[dict], *, restores: bool, now: datetime | None = None) -> dict[str, int]:
    """Compare a run with the stored rows, raise and resolve the alerts and
    store what changed. Returns how many alerts were ``raised`` and
    ``resolved`` and how many losses are ``held`` for the next run. An alert
    that fails is tried again by the next run."""
    now = now or datetime.now(UTC)
    known = {(row["kind"], row["ref"]): row for row in await db.list_single_point_states()}
    steps = decide(known, verdicts, now=now, restores=restores)
    counts = {"raised": 0, "resolved": 0, "held": 0}
    completed = []
    for step in steps:
        row = step.row
        key = dedup_key(str(row["kind"]), str(row["ref"]))
        if row.get("suspect"):
            counts["held"] += 1
        try:
            if step.action == RAISE:
                row["alerted"] = await _raise(row)
                counts["raised"] += int(row["alerted"])
            elif step.action == RESOLVE:
                await db.resolve_monitoring_alerts(key)
                row["alerted"] = False
                counts["resolved"] += 1
            elif step.action == CLOSE:
                await db.resolve_monitoring_alerts(key, notify=False)
                row["alerted"] = False
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one alert never stops the others; the next run tries again
            LOGGER.warning("single points: the alert of %s failed: %s", key, type(exc).__name__)
            if step.action in (RESOLVE, CLOSE):
                # Keep the open state so the next confirmed recovery can retry.
                continue
        completed.append(step)
    await db.save_single_point_states(
        [step.row for step in completed if not step.forget],
        unaccepted=[(step.row["kind"], step.row["ref"]) for step in completed if step.restored],
        forgotten=[(step.row["kind"], step.row["ref"]) for step in completed if step.forget],
    )
    return counts


# ── What the list shows of it, and the acceptance ────────────────────────────


def _mark(row: Mapping[str, Any]) -> dict[str, Any]:
    accepted = None
    if row.get("accepted_reason"):
        accepted = {"reason": row["accepted_reason"], "by": row.get("accepted_by") or "", "at": row.get("accepted_at")}
    return {
        "lost_backup": bool(row.get("lost")),
        "since": row.get("changed_at") if row.get("state") == single_points.SINGLE_POINT else None,
        "alerted": bool(row.get("alerted")),
        "accepted": accepted,
    }


async def marks() -> dict[Key, dict[str, Any]]:
    """``(kind, ref)`` -> what the list shows of each single point the
    watch holds: ``lost_backup`` (it had one before), ``since``, whether its
    alert is open and who ``accepted`` it, when and why (``None``: nobody)."""
    return {
        (row["kind"], row["ref"]): _mark(row)
        for row in await db.list_single_point_states()
        if row["state"] == single_points.SINGLE_POINT
    }


async def _may_read(request: Any, kind: str) -> None:
    features = await caller_features(request)
    if kind == single_points.CIRCUIT and features is not None and "circuits" not in features:
        raise HTTPException(status_code=404, detail=NOT_LISTED)


async def accept(request: Any, kind: str, ref: str, reason: str) -> dict[str, Any]:
    """Accept a single point as known, with why: its open alert is closed
    with no notice and none is raised while it stays a single point. 404
    when the check does not hold it as one."""
    await _may_read(request, kind)
    user = _session_user(request)
    row = await db.accept_single_point(kind, ref, reason, user, datetime.now(UTC))
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_LISTED)
    await db.resolve_monitoring_alerts(dedup_key(kind, ref), resolved_by=user or "accepted", notify=False)
    await _audit(
        "topology",
        "single_points.accepted",
        user=user,
        detail=f"kind={kind} ref='{ref}' label='{row['label']}' reason='{reason}'",
        correlation_id=_corr_id(request),
    )
    return {"kind": kind, "id": ref, "label": row["label"], **_mark(row)}


async def unaccept(request: Any, kind: str, ref: str) -> dict[str, Any]:
    """Take an acceptance back. One that lost its backup raises its alert
    again at the next run. 404 when it is not accepted."""
    await _may_read(request, kind)
    row = await db.unaccept_single_point(kind, ref)
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_ACCEPTED)
    user = _session_user(request)
    await _audit(
        "topology",
        "single_points.acceptance_removed",
        user=user,
        detail=f"kind={kind} ref='{ref}' label='{row['label']}'",
        correlation_id=_corr_id(request),
    )
    return {"kind": kind, "id": ref, "label": row["label"], **_mark(row)}
