"""Escalation policies: who hears about an alert, and when, while nobody
acknowledges it (docs/alert-notification-channels.md, "Escalation policies").

A policy is a list of steps. Each step names notification channels, an
on-call rotation, or both, and when it is sent: ``after_minutes`` from the
alert being raised. When the last step has been sent and the alert is still
open and unacknowledged, the policy can repeat: the whole chain again,
``repeat_after_minutes`` after the last step, ``repeat_count`` times at most.

Which policy an alert follows: its rule's (``alert_rules.escalation_policy_id``),
else the default policy (``is_default``); none, when neither is set or the
policy is disabled. A policy covers only alerts raised after it was created,
so making one the default does not page for every alert already open.

An on-call rotation is a list of members, each with the notification
channel that reaches them, who take turns of ``shift_hours`` from
``starts_at``. A step that names a rotation notifies the member on call when
the step is sent.

The pass (``run_policy_pass``) runs inside the alert escalation loop
(``netcontrol.routes.monitoring._run_alert_escalation``, one server per
interval). Each step reached is a row in ``alert_escalation_steps`` (the
alert's timeline, and where the policy goes on from) written before the
notice is sent, so a step is sent once. The notice goes through the
notification channels as ``event: policy_step`` (``db.send_alert_notice``),
each channel's severity floor applying as for any notice. The raise notice
itself still goes to the rule's channels or the default channels; a policy
adds to it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db

from netcontrol.routes.metrics_engine import _parse_db_time
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.escalation")

MAX_STEPS = 10
MAX_STEP_MINUTES = 7 * 24 * 60
MAX_REPEATS = 10
MAX_REPEAT_MINUTES = 7 * 24 * 60
MAX_MEMBERS = 50
MAX_SHIFT_HOURS = 24 * 90
MAX_CHANNELS_PER_STEP = 20
POLICY_STEP_EVENT = "policy_step"


# ── Checking what a user sends ──────────────────────────────────────────────


def check_int(value: Any, field: str, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a whole number")
    try:
        number = int(value)
    except TypeError, ValueError:
        raise ValueError(f"{field} must be a whole number") from None
    if isinstance(value, float) and value != number:
        raise ValueError(f"{field} must be a whole number")
    if not low <= number <= high:
        raise ValueError(f"{field} must be between {low} and {high}")
    return number


def _channel_list(value: Any, field: str, known_channels: set[str]) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of channel ids")
    out: list[str] = []
    for item in value:
        cid = str(item or "").strip()
        if not cid or cid in out:
            continue
        if cid not in known_channels:
            raise ValueError(f"{field}: no notification channel {cid}")
        out.append(cid)
    if len(out) > MAX_CHANNELS_PER_STEP:
        raise ValueError(f"{field}: at most {MAX_CHANNELS_PER_STEP} channels")
    return out


def check_steps(raw: Any, known_channels: set[str], known_rotations: set[int]) -> list[dict]:
    """A policy's steps, checked: 1 to ``MAX_STEPS``, each with
    ``after_minutes`` (0 to a week, each later than the one before),
    ``channel_ids`` of channels that exist, an optional ``rotation_id`` of a
    rotation that exists, and at least one of the two. Raises ValueError
    naming the step."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("steps: a policy needs at least one step")
    if len(raw) > MAX_STEPS:
        raise ValueError(f"steps: at most {MAX_STEPS}")
    steps: list[dict] = []
    before = -1
    for i, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"step {i}: must be an object")
        after = check_int(item.get("after_minutes", 0), f"step {i} after_minutes", 0, MAX_STEP_MINUTES)
        if after <= before:
            raise ValueError(f"step {i}: after_minutes must be later than step {i - 1}'s")
        before = after
        channels = _channel_list(item.get("channel_ids"), f"step {i} channel_ids", known_channels)
        rotation = item.get("rotation_id")
        rotation_id: int | None = None
        if rotation not in (None, "", 0):
            rotation_id = check_int(rotation, f"step {i} rotation_id", 1, 2**31 - 1)
            if rotation_id not in known_rotations:
                raise ValueError(f"step {i}: no on-call rotation {rotation_id}")
        if not channels and rotation_id is None:
            raise ValueError(f"step {i}: name a channel or an on-call rotation")
        steps.append({"after_minutes": after, "channel_ids": channels, "rotation_id": rotation_id})
    return steps


def check_repeat(repeat_count: Any, repeat_after_minutes: Any) -> tuple[int, int]:
    """``(repeat_count, repeat_after_minutes)``: 0 to ``MAX_REPEATS``
    repeats; with any, the wait is 1 minute to a week."""
    count = check_int(repeat_count or 0, "repeat_count", 0, MAX_REPEATS)
    if count == 0:
        return 0, 0
    return count, check_int(repeat_after_minutes, "repeat_after_minutes", 1, MAX_REPEAT_MINUTES)


def check_members(raw: Any, known_channels: set[str]) -> list[dict]:
    """A rotation's members in turn order: 1 to ``MAX_MEMBERS``, each a
    ``name`` and the ``channel_id`` of a channel that reaches them."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("members: a rotation needs at least one member")
    if len(raw) > MAX_MEMBERS:
        raise ValueError(f"members: at most {MAX_MEMBERS}")
    members: list[dict] = []
    for i, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"member {i}: must be an object")
        name = str(item.get("name") or "").strip()[:100]
        if not name:
            raise ValueError(f"member {i}: a name is required")
        cid = str(item.get("channel_id") or "").strip()
        if cid not in known_channels:
            raise ValueError(f"member {i}: no notification channel {cid or '(none)'}")
        members.append({"name": name, "channel_id": cid})
    return members


def check_starts_at(raw: Any) -> str:
    """A rotation's first handover as stored UTC text (``YYYY-MM-DD HH:MM:SS``);
    a time without a zone is UTC."""
    parsed = _parse_db_time(str(raw or "").strip().replace("Z", "+00:00"))
    if parsed is None:
        raise ValueError("starts_at must be a date and time (ISO 8601)")
    return _db_text(parsed)


def _db_text(value: datetime) -> str:
    """UTC text as ``datetime('now')`` stores it."""
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


# ── On call ─────────────────────────────────────────────────────────────────


def oncall_member(rotation: dict, now: datetime) -> tuple[dict | None, datetime | None]:
    """The member on call at ``now`` and when the next handover is: turns of
    ``shift_hours`` from ``starts_at``, in member order, round and round.
    Before ``starts_at`` the first member is on call. ``(None, None)`` for a
    rotation without members."""
    members = [m for m in rotation.get("members") or [] if isinstance(m, dict)]
    if not members:
        return None, None
    shift = timedelta(hours=max(1, int(rotation.get("shift_hours") or 1)))
    start = _parse_db_time(str(rotation.get("starts_at") or "")) or now
    if now < start:
        return members[0], start
    turns = int((now - start) / shift)
    return members[turns % len(members)], start + shift * (turns + 1)


# ── When each step is due ───────────────────────────────────────────────────


@dataclass(frozen=True)
class NextStep:
    cycle: int
    step: int
    cycle_started_at: datetime
    due_at: datetime


def next_step(policy: dict, raised_at: datetime, last: dict | None) -> NextStep | None:
    """The step an alert reaches next under ``policy``, after ``last`` (its
    newest ``alert_escalation_steps`` row, None before any), or None when
    the policy is done with it.

    Repeat 0 starts when the alert was raised plus the first step's wait;
    step i is due its own ``after_minutes`` less the first's after that.
    Repeat k+1 starts ``repeat_after_minutes`` after repeat k's last step
    was sent. A step removed from the policy meanwhile ends the repeat."""
    steps = policy.get("steps") or []
    if not steps:
        return None
    first_wait = int(steps[0].get("after_minutes") or 0)

    def at(cycle: int, step: int, start: datetime) -> NextStep:
        offset = int(steps[step].get("after_minutes") or 0) - first_wait
        return NextStep(cycle, step, start, start + timedelta(minutes=offset))

    if last is None:
        return at(0, 0, raised_at + timedelta(minutes=first_wait))
    cycle = int(last.get("cycle") or 0)
    step = int(last.get("step") or 0)
    start = _parse_db_time(str(last.get("cycle_started_at") or "")) or raised_at
    if step + 1 < len(steps):
        return at(cycle, step + 1, start)
    if cycle >= int(policy.get("repeat_count") or 0):
        return None
    fired = _parse_db_time(str(last.get("fired_at") or "")) or start
    return at(cycle + 1, 0, fired + timedelta(minutes=int(policy.get("repeat_after_minutes") or 0)))


# ── The pass ────────────────────────────────────────────────────────────────


def _policy_for(alert: dict, policies: dict[int, dict], default: dict | None) -> dict | None:
    rule_policy = alert.get("rule_policy_id")
    policy = policies.get(int(rule_policy)) if rule_policy else default
    if policy is None or not policy.get("enabled"):
        return None
    return policy


async def _send_step(
    alert_id: int, policy: dict, nxt: NextStep, rotations: dict[int, dict], now: datetime, quiet: datetime | None
) -> bool:
    """Keep the step on the alert's timeline, then send its notice. A step due
    before ``quiet`` (an undo opened the alert again then) is kept, not sent.
    Returns whether this pass reached it (False: another got there first)."""
    step = policy["steps"][nxt.step]
    channels = [str(c) for c in step.get("channel_ids") or []]
    rotation_name = oncall_name = note = ""
    rotation_id = step.get("rotation_id")
    if rotation_id:
        rotation = rotations.get(int(rotation_id))
        if rotation is None:
            note = "its on-call rotation was removed"
        else:
            rotation_name = str(rotation.get("name") or "")
            member, _handover = oncall_member(rotation, now)
            if member is None:
                note = "its on-call rotation has no members"
            else:
                oncall_name = str(member.get("name") or "")
                if member.get("channel_id") and member["channel_id"] not in channels:
                    channels.append(str(member["channel_id"]))
    if not channels and not note:
        note = "no channel to notify"
    held_back = quiet is not None and nxt.due_at <= quiet
    if held_back:
        channels, note = [], "not sent: it came due while the alert was closed or acknowledged"
    recorded = await db.record_escalation_step(
        alert_id,
        policy_id=int(policy["id"]),
        policy_name=str(policy.get("name") or ""),
        cycle=nxt.cycle,
        step=nxt.step,
        cycle_started_at=_db_text(nxt.cycle_started_at),
        fired_at=_db_text(now),
        channel_ids=channels,
        rotation_name=rotation_name,
        oncall_name=oncall_name,
        note=note,
    )
    if not recorded:
        return False
    if held_back:
        return True
    await db.send_alert_notice(
        alert_id,
        channels,
        {
            "event": POLICY_STEP_EVENT,
            "policy_name": str(policy.get("name") or ""),
            "step_number": nxt.step + 1,
            "repeat": nxt.cycle,
            "oncall_name": oncall_name,
        },
    )
    return True


async def run_policy_pass(now: datetime | None = None) -> int:
    """Send every escalation policy step that has come due for an open,
    unacknowledged alert (several for one alert when the pass was late).
    Returns how many steps it sent. Never raises for one alert."""
    now = now or datetime.now(UTC)
    all_policies = await db.list_escalation_policies()
    if not all_policies:
        return 0
    policies = {int(p["id"]): p for p in all_policies}
    default = next((p for p in all_policies if p.get("is_default") and p.get("enabled")), None)
    rotations = {int(r["id"]): r for r in await db.list_oncall_rotations()}
    alerts = await db.list_open_alerts_for_policies()
    last_steps = await db.list_last_escalation_steps()
    sent = 0
    for alert in alerts:
        policy = _policy_for(alert, policies, default)
        if policy is None:
            continue
        raised = _parse_db_time(str(alert.get("created_at") or ""))
        policy_created = _parse_db_time(str(policy.get("created_at") or ""))
        if raised is None or (policy_created is not None and raised < policy_created):
            continue
        alert_id = int(alert["id"])
        quiet = _parse_db_time(str(alert.get("notices_quiet_before") or ""))
        last = last_steps.get(alert_id)
        if last is not None and last.get("policy_id") not in (None, policy["id"]):
            continue  # its rule now names another policy: this one is done with it
        try:
            for _ in range(MAX_STEPS * (MAX_REPEATS + 1)):
                nxt = next_step(policy, raised, last)
                if nxt is None or nxt.due_at > now:
                    break
                if not await _send_step(alert_id, policy, nxt, rotations, now, quiet):
                    break
                sent += 1
                last = {
                    "policy_id": policy["id"],
                    "cycle": nxt.cycle,
                    "step": nxt.step,
                    "cycle_started_at": _db_text(nxt.cycle_started_at),
                    "fired_at": _db_text(now),
                }
        except Exception as exc:  # noqa: BLE001 - one alert must not stop the pass
            LOGGER.warning("escalation policy: alert %s not stepped: %s", alert_id, type(exc).__name__)
    return sent
