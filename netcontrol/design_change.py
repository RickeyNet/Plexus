"""Design checks around a change: what the checks that cover the changed
devices said before it and after it, and what that makes of each subject
(docs/deployments.md "Design checks before and after",
docs/upgrade-tool-guide.md "Design checks around the upgrade").

Pure. A deployment and an upgrade campaign run the checks through
``netcontrol/routes/change_checks.py``, which evaluates them without storing
a result of the check itself, and keeps the two runs in
``change_design_checks`` (``routes/db/design_checks.py``).

A *snapshot* is one run: per check its name and revision, and per subject
its result, summary and devices (``subject``). ``compare`` sets two
snapshots side by side:

- ``newly_failed``: fails now and passed before, or is a subject the run
  before did not find. Only this one can fail a verification
  (``DesignCheckRule.fail_on_new``).
- ``already_failed``: failed before too, or was an accepted exception: never
  blamed on the change.
- ``fixed``: failed before and passes now.
- ``not_read``: not read after the change, no longer found, or failing now
  while it was not read before. It cannot be told whether the change caused
  it, so it is shown and never fails a verification.

A reading of a changed device taken before the run began is not that run's:
the subject is then *not read* (``subject``), so a value from before the
change is never judged as the state after it. A check that was changed,
switched off or deleted between the two runs, or that the run before did not
evaluate, is not compared and named in ``not_compared``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from netcontrol.design_links import EXCEPTED, FAIL, NOT_READ, PASS
from netcontrol.service_status import iso_z, parse_utc

NEWLY_FAILED, ALREADY_FAILED, FIXED, UNREAD, PASSED = "newly_failed", "already_failed", "fixed", "not_read", "passed"
# The order rows are listed in; ``PASSED`` rows are counted, not listed.
OUTCOMES = (NEWLY_FAILED, UNREAD, ALREADY_FAILED, FIXED)
# The subjects one run keeps, over all checks, and the rows a comparison lists.
SUBJECTS_MAX = 2000
ROWS_MAX = 300
# The reasons a failed verification names; the others are counted.
REASONS_MAX = 5

NOT_RUN_BEFORE = "The design checks were not run before the change, so nothing is compared"
NO_LONGER_FOUND = "No longer found after the change"
UNREAD_BEFORE = "Fails now, and was not read before the change: it cannot be told whether the change caused it"


class DesignCheckRule(BaseModel):
    """Whether a change runs the design checks that cover its devices before
    and after it, and whether a new failure fails its verification."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    fail_on_new: bool = False


def stored_rule(value: Any) -> DesignCheckRule:
    """The rule as stored (JSON text or a dict); off when there is none or it
    is one the form could not have saved (a change made before the option
    existed)."""
    if not value:
        return DesignCheckRule()
    try:
        if isinstance(value, str):
            return DesignCheckRule.model_validate_json(value)
        return DesignCheckRule.model_validate(value)
    except ValidationError:
        return DesignCheckRule()


def subject(
    result: Mapping[str, Any],
    *,
    accepted: Iterable[tuple[str, str]] = (),
    changed: Iterable[int] = (),
    since: datetime | None = None,
    names: Mapping[int, str] | None = None,
) -> dict[str, Any]:
    """One evaluated result as a snapshot keeps it. ``accepted``: the
    (subject, difference) pairs an exception that holds accepts; such a
    failure is ``excepted``. ``changed`` and ``since``: a reading of one of
    those devices taken before ``since`` makes the subject *not read*."""
    value, summary = str(result["result"]), str(result.get("summary") or "")
    if value == FAIL and (str(result["subject_key"]), str(result.get("difference") or "")) in set(accepted):
        value = EXCEPTED
    # Stored times are whole seconds: a reading of the second the run began in is the run's.
    moment = parse_utc(since)
    moment = moment.replace(microsecond=0) if moment is not None else None
    devices = {int(host_id) for host_id in changed}
    if value != NOT_READ and moment is not None:
        stale = sorted(
            {
                int(end["host_id"])
                for end in (result.get("values") or {}).get("ends") or []
                if int(end.get("host_id") or 0) in devices
                for at in [parse_utc(end.get("read_at"))]
                if at is not None and at < moment
            }
        )
        if stale:
            known = names or {}
            listed = ", ".join(known.get(host_id) or f"device {host_id}" for host_id in stale)
            value, summary = NOT_READ, f"Not read at this time: {listed}"
    return {"result": value, "summary": summary, "host_ids": [int(h) for h in result.get("host_ids") or []]}


def snapshot(checks: Mapping[int, Mapping[str, Any]], now: datetime) -> dict[str, Any]:
    """One run as it is stored. ``checks``: check id -> ``name``,
    ``revision`` and ``subjects`` (subject key -> ``subject``). Beyond
    ``SUBJECTS_MAX`` subjects the rest are left out and ``cut`` says so."""
    kept: dict[str, Any] = {}
    room, cut = SUBJECTS_MAX, False
    for check_id in sorted(checks):
        check = checks[check_id]
        subjects = dict(sorted(check["subjects"].items())[:room])
        cut = cut or len(subjects) < len(check["subjects"])
        room -= len(subjects)
        kept[str(int(check_id))] = {
            "name": str(check["name"]),
            "revision": int(check["revision"]),
            "subjects": subjects,
        }
    return {"at": iso_z(now), "checks": kept, "cut": cut}


def kept_subjects(before: Mapping[str, Any] | None) -> dict[int, set[str]]:
    """Check id -> the subjects the run before kept: the run after keeps
    them too, also when their devices are no longer the changed ones."""
    checks = (before or {}).get("checks") or {}
    return {int(check_id): set(check.get("subjects") or {}) for check_id, check in checks.items()}


def _outcome(before: str | None, after: str | None) -> str:
    if after == FAIL:
        if before in (FAIL, EXCEPTED):
            return ALREADY_FAILED
        return UNREAD if before == NOT_READ else NEWLY_FAILED
    if after in (PASS, EXCEPTED):
        return FIXED if before == FAIL and after == PASS else PASSED
    return UNREAD


def compare(before: Mapping[str, Any] | None, after: Mapping[str, Any], rule: DesignCheckRule) -> dict[str, Any]:
    """What the change made of each subject (module docstring). Without a
    run before it, nothing is compared and nothing fails."""
    result: dict[str, Any] = {
        "compared": before is not None,
        "before_at": (before or {}).get("at"),
        "after_at": after.get("at"),
        "fail_on_new": rule.fail_on_new,
        "counts": dict.fromkeys((*OUTCOMES, PASSED), 0),
        "rows": [],
        "truncated": bool((before or {}).get("cut") or after.get("cut")),
        "not_compared": [],
        "note": "" if before is not None else NOT_RUN_BEFORE,
        "failed": False,
    }
    if before is None:
        return result
    earlier, later = before.get("checks") or {}, after.get("checks") or {}
    rows: list[dict[str, Any]] = []
    for check_id in sorted({*earlier, *later}, key=int):
        old, new = earlier.get(check_id), later.get(check_id)
        if old is None or new is None or int(old["revision"]) != int(new["revision"]):
            result["not_compared"].append(str((new or old or {}).get("name") or ""))
            continue
        for key in sorted({*old["subjects"], *new["subjects"]}):
            was, now = old["subjects"].get(key), new["subjects"].get(key)
            outcome = _outcome((was or {}).get("result"), (now or {}).get("result"))
            result["counts"][outcome] += 1
            if outcome == PASSED:
                continue
            summary = str((now or {}).get("summary") or "")
            if now is None:
                summary = NO_LONGER_FOUND
            elif outcome == UNREAD and now["result"] == FAIL:
                summary = f"{UNREAD_BEFORE}. {summary}"
            rows.append(
                {
                    "check_id": int(check_id),
                    "check": str(new["name"]),
                    "subject_key": key,
                    "host_ids": list((now or was or {}).get("host_ids") or []),
                    "outcome": outcome,
                    "before": (was or {}).get("result"),
                    "after": (now or {}).get("result"),
                    "summary": summary,
                    "before_summary": str((was or {}).get("summary") or ""),
                }
            )
    rows.sort(key=lambda row: (OUTCOMES.index(row["outcome"]), row["check"], row["subject_key"]))
    result["truncated"] = result["truncated"] or len(rows) > ROWS_MAX
    result["rows"] = rows[:ROWS_MAX]
    result["failed"] = rule.fail_on_new and result["counts"][NEWLY_FAILED] > 0
    return result


def reasons(result: Mapping[str, Any] | None) -> list[str]:
    """Why the comparison fails a verification: the new failures, when the
    rule asks for that. Empty otherwise."""
    if not result or not result.get("failed"):
        return []
    new = [row for row in result.get("rows") or [] if row["outcome"] == NEWLY_FAILED]
    texts = [f"Design check {row['check']} newly fails: {row['summary']}" for row in new[:REASONS_MAX]]
    more = int(result["counts"][NEWLY_FAILED]) - len(texts)
    return [*texts, f"{more} more design check failure(s) are new"] if more > 0 else texts


def said(result: Mapping[str, Any]) -> str:
    """One line for a change's log."""
    if not result.get("compared"):
        return str(result.get("note") or NOT_RUN_BEFORE)
    counts = result["counts"]
    return (
        f"{counts[NEWLY_FAILED]} newly failed, {counts[ALREADY_FAILED]} failed before too, "
        f"{counts[FIXED]} fixed, {counts[UNREAD]} not read, {counts[PASSED]} passed"
    )


def visible(
    result: Mapping[str, Any] | None, *, readable: Iterable[int] | None = None, details: bool = True
) -> dict[str, Any] | None:
    """The comparison as one caller may read it. ``readable``: the devices
    of a caller limited to some inventory groups (None: no limit); such a
    caller gets, and has counted, only the rows whose devices are all
    theirs, and no names of checks that were not compared. ``details``
    false (no right to the design checks): the counts only."""
    if result is None:
        return None
    shown = {**result, "rows": list(result.get("rows") or [])}
    if readable is not None:
        allowed = {int(host_id) for host_id in readable}
        shown["rows"] = [row for row in shown["rows"] if all(int(h) in allowed for h in row["host_ids"] if int(h) > 0)]
        counts = dict.fromkeys(OUTCOMES, 0)
        for row in shown["rows"]:
            counts[row["outcome"]] += 1
        # How many passed is not kept per device.
        shown["counts"] = {**counts, PASSED: None}
        shown["not_compared"] = []
    if not details:
        shown["rows"], shown["not_compared"] = [], []
    shown["details"] = details
    return shown


def decode(text: str | None) -> dict[str, Any] | None:
    """A stored snapshot or comparison; None when there is none."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
