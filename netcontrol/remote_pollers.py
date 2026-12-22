"""Remote polling agents, central side: which hosts a remote poller polls,
the scheduler's split, the poller offline alert and what the Devices tab
shows (docs/remote-pollers.md).

**Assignment.** An inventory group is polled by at most one poller
(``group_poller_assignments``); its hosts follow it. A host may choose for
itself (``host_poller_assignments``): a poller, or ``central`` over its
group's poller. A sub-group does not inherit its parent's poller (the same
rule as the group poll interval). Only an *enabled* poller polls: the hosts
of a disabled poller are polled centrally, as before they were assigned.
``effective_pollers`` is the pure decision.

**The central scheduler** (``netcontrol.routes.monitoring``) never polls a
host a poller polls (``split_remote_targets``). A manual poll of such a
host queues a poll-now request the poller takes at its next check-in and
says so.

**Offline.** An enabled poller with hosts that has not checked in for
``poller_offline_after_intervals`` global poll intervals (at least
``MIN_OFFLINE_SECONDS``) raises one ``poller_offline`` alert (critical,
dedup key ``poller:<id>:poller_offline``) on the first of its hosts; it is
resolved when the poller checks in again (``resolve_offline``) or no longer
polls anything. A host that gets no poll rows meanwhile (failover ``none``)
is never reported down by the host down logic, which reads failed polls:
no data is not down.

**Failover** (migration 0170). Each poller has a policy for its hosts while
it is *failed*: offline, or back but not yet *stable* (it checked in again
less than one global poll interval after ``returned_at``, its first
check-in after the gap: the hysteresis that keeps hosts from flapping).
``central`` (the default): the central scheduler polls them; ``poller``:
its backup poller does, if the backup is enabled, online and not failed
itself, else central (a failover never follows the backup's own policy, so
it cannot loop); ``none``: nobody (as before failover existed). Failover is
an overlay computed at each pass (``plan_pollers``): the stored
assignments are never rewritten, so the hosts go back by themselves once
the poller is stable. Each host has one effective poller at any time, so
central and a poller never both poll it in one cycle; a late post of the
assigned poller for its own hosts is still accepted.

**Probes and path tests** (migration 0215). A synthetic probe or a path
test may name a poller (``poller_id``) that runs it from its site; the
poller's failover policy applies to it as to its hosts (``CheckPlan``).
The central schedulers skip the checks a poller runs now
(``central_check_skips``).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol.managed_targets import split_by_confirmation
from netcontrol.remote_poller_protocol import MAX_POLL_NOW_HOSTS
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.remote_pollers")

OFFLINE_ALERT_TYPE = "poller"
OFFLINE_METRIC = "poller_offline"
# The poller offline threshold never goes below this.
MIN_OFFLINE_SECONDS = 300.0

STATE_ONLINE = "online"
STATE_OFFLINE = "offline"
STATE_DISABLED = "disabled"
STATE_NEVER = "never"  # created, never checked in (offline once the threshold passes)

MODE_INHERIT = "inherit"
MODE_CENTRAL = "central"
MODE_POLLER = "poller"

FAILOVER_CENTRAL = "central"
FAILOVER_POLLER = "poller"
FAILOVER_NONE = "none"
FAILOVER_POLICIES = (FAILOVER_CENTRAL, FAILOVER_POLLER, FAILOVER_NONE)


def effective_pollers(
    hosts: Iterable[Mapping[str, Any]],
    group_rows: Mapping[int, int],
    host_rows: Mapping[int, int | None],
    enabled: Iterable[int],
) -> dict[int, int]:
    """``{host id: poller id}`` of the hosts an enabled poller polls: the
    host's own choice (a poller, or ``None``: central), else its group's
    poller. A host left out is polled centrally."""
    on = set(enabled)
    out: dict[int, int] = {}
    for host in hosts:
        host_id = int(host["id"])
        if host_id in host_rows:
            poller_id = host_rows[host_id]
        else:
            group_id = host.get("group_id")
            poller_id = group_rows.get(int(group_id)) if group_id is not None else None
        if poller_id is not None and poller_id in on:
            out[host_id] = poller_id
    return out


@dataclass
class PollerPlan:
    """Who polls each host now. ``assigned``: the stored assignment (enabled
    pollers only); ``effective``: after failover, the hosts a remote poller
    polls now (a host left out is polled centrally, or by nobody when it is
    in ``assigned`` and not in ``failover``); ``failover``: ``{host id:
    (its failed poller, the backup poller or None: central)}``."""

    assigned: dict[int, int] = field(default_factory=dict)
    effective: dict[int, int] = field(default_factory=dict)
    failover: dict[int, tuple[int, int | None]] = field(default_factory=dict)
    pollers: dict[int, dict] = field(default_factory=dict)


def plan_pollers(
    hosts: Iterable[Mapping[str, Any]],
    group_rows: Mapping[int, int],
    host_rows: Mapping[int, int | None],
    pollers: Mapping[int, dict],
    now: float,
    threshold: float,
    interval: float,
) -> PollerPlan:
    """``effective_pollers`` with the failover overlay (``failover_routes``)."""
    assigned = effective_pollers(hosts, group_rows, host_rows, [pid for pid, p in pollers.items() if p["enabled"]])
    routes = failover_routes(pollers, now, threshold, interval)
    plan = PollerPlan(assigned=assigned, pollers=dict(pollers))
    for host_id, poller_id in assigned.items():
        if poller_id not in routes:
            plan.effective[host_id] = poller_id
            continue
        to = routes[poller_id]
        plan.failover[host_id] = (poller_id, to)
        if to is not None:
            plan.effective[host_id] = to
    return plan


async def poller_plan(hosts: Iterable[Mapping[str, Any]], now: float | None = None) -> PollerPlan:
    """``plan_pollers`` of these hosts from the stored assignments, now."""
    groups, own, pollers = await db.get_poller_assignment_rows()
    now = time.time() if now is None else now
    return plan_pollers(list(hosts), groups, own, pollers, now, offline_after_seconds(), interval_seconds())


async def assigned_pollers(hosts: Iterable[Mapping[str, Any]]) -> tuple[dict[int, int], dict[int, dict]]:
    """The hosts a remote poller polls now (``PollerPlan.effective``: after
    failover), and every poller by id."""
    plan = await poller_plan(hosts)
    return plan.effective, plan.pollers


def interval_seconds(config: Mapping[str, Any] | None = None) -> float:
    """The global poll interval (the failover hand-back waits one)."""
    config = state.MONITORING_CONFIG if config is None else config
    return float(str(config.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"])))


def offline_after_seconds(config: Mapping[str, Any] | None = None) -> float:
    """How long an enabled poller may go without a check-in before it is
    offline: ``poller_offline_after_intervals`` global poll intervals, at
    least ``MIN_OFFLINE_SECONDS``."""
    config = state.MONITORING_CONFIG if config is None else config
    defaults = state.MONITORING_DEFAULTS
    cycles = float(str(config.get("poller_offline_after_intervals", defaults["poller_offline_after_intervals"])))
    return max(MIN_OFFLINE_SECONDS, interval_seconds(config) * cycles)


def poller_state(poller: Mapping[str, Any], now: float, threshold: float) -> str:
    """``disabled``, ``online``, ``offline``, or ``never`` (created less than
    ``threshold`` ago and not yet checked in)."""
    if not poller.get("enabled"):
        return STATE_DISABLED
    seen = poller.get("last_seen_epoch")
    if seen is None:
        created = poller.get("created_epoch")
        return STATE_NEVER if created is not None and now - float(created) <= threshold else STATE_OFFLINE
    return STATE_ONLINE if now - float(seen) <= threshold else STATE_OFFLINE


def recovering(poller: Mapping[str, Any], now: float, threshold: float, interval: float) -> bool:
    """Online again after being offline, but not yet checked in over one
    full ``interval`` since its return: its hosts stay failed over."""
    if poller_state(poller, now, threshold) != STATE_ONLINE:
        return False
    returned, seen = poller.get("returned_epoch"), poller.get("last_seen_epoch")
    return returned is not None and seen is not None and float(seen) - float(returned) < interval


def is_failed(poller: Mapping[str, Any], now: float, threshold: float, interval: float) -> bool:
    """An enabled poller whose hosts fail over: offline or ``recovering``."""
    if not poller.get("enabled"):
        return False
    return poller_state(poller, now, threshold) == STATE_OFFLINE or recovering(poller, now, threshold, interval)


def failover_routes(
    pollers: Mapping[int, Mapping[str, Any]], now: float, threshold: float, interval: float
) -> dict[int, int | None]:
    """``{failed poller id: its backup poller id, or None: central}`` of the
    failed pollers whose policy is not ``none``. A backup takes over only
    when it is enabled, online and not failed itself; else central. The
    backup's own policy is never followed (no chain, no loop)."""
    failed = {pid for pid, p in pollers.items() if is_failed(p, now, threshold, interval)}
    routes: dict[int, int | None] = {}
    for poller_id in sorted(failed):
        poller = pollers[poller_id]
        policy = str(poller.get("failover_policy") or FAILOVER_CENTRAL)
        if policy == FAILOVER_NONE:
            continue
        backup_id = poller.get("backup_poller_id")
        backup = pollers.get(int(backup_id)) if policy == FAILOVER_POLLER and backup_id is not None else None
        usable = (
            backup is not None
            and int(backup["id"]) != poller_id
            and int(backup["id"]) not in failed
            and poller_state(backup, now, threshold) == STATE_ONLINE
        )
        routes[poller_id] = int(backup["id"]) if usable and backup is not None else None
    return routes


def failover_info(to: int | None, pollers: Mapping[int, Mapping[str, Any]]) -> dict:
    """Where a failed poller's hosts went, as the API answers it:
    ``{to: central | poller, poller_id, poller_name}``."""
    if to is None:
        return {"to": FAILOVER_CENTRAL, "poller_id": None, "poller_name": None}
    return {"to": FAILOVER_POLLER, "poller_id": to, "poller_name": str(pollers[to]["name"]) if to in pollers else None}


def failover_text(to: int | None, pollers: Mapping[int, Mapping[str, Any]]) -> str:
    """``polled centrally`` / ``polled by backup poller 'name'``."""
    if to is None:
        return "polled centrally"
    return f"polled by backup poller '{failover_info(to, pollers)['poller_name'] or to}'"


# ── Probes and path tests on a poller ────────────────────────────────────────

# ``CheckPlan.runner``: nobody runs the check now (its poller is failed and
# its failover policy is ``none``).
NO_RUNNER = -1


@dataclass
class CheckPlan:
    """Who runs a synthetic probe or a path test whose ``poller_id`` names a
    remote poller, now: the poller itself, after failover its backup poller
    or central (the poller's **Failover** setting, as for its hosts), or
    nobody (failover ``none``). A check with no poller, or whose poller is
    unknown or disabled, runs on central."""

    pollers: dict[int, dict] = field(default_factory=dict)
    routes: dict[int, int | None] = field(default_factory=dict)
    failed: set[int] = field(default_factory=set)

    def runner(self, poller_id: int | None) -> int | None:
        """The poller id that runs the check, ``None`` for central, or
        ``NO_RUNNER``."""
        if poller_id is None:
            return None
        poller = self.pollers.get(int(poller_id))
        if poller is None or not poller.get("enabled"):
            return None
        if int(poller_id) in self.routes:
            return self.routes[int(poller_id)]
        if int(poller_id) in self.failed:
            return NO_RUNNER
        return int(poller_id)

    def central_skips(self) -> set[int]:
        """The pollers whose checks central does not run now."""
        return {pid for pid in self.pollers if self.runner(pid) is not None}

    def run_by(self, runner_id: int) -> set[int]:
        """The pollers whose checks ``runner_id`` runs now (its own, and
        those of the pollers it is the active backup of)."""
        return {pid for pid in self.pollers if self.runner(pid) == runner_id}

    def failover(self, poller_id: int | None) -> dict | None:
        """``failover_info`` of a check's poller while it is failed over,
        else None."""
        if poller_id is None or int(poller_id) not in self.routes:
            return None
        return failover_info(self.routes[int(poller_id)], self.pollers)


def plan_checks(pollers: Mapping[int, dict], now: float, threshold: float, interval: float) -> CheckPlan:
    failed = {pid for pid, p in pollers.items() if is_failed(p, now, threshold, interval)}
    return CheckPlan(dict(pollers), failover_routes(pollers, now, threshold, interval), failed)


async def check_plan(now: float | None = None) -> CheckPlan:
    """``plan_checks`` of the stored pollers, now."""
    _groups, _own, pollers = await db.get_poller_assignment_rows()
    now = time.time() if now is None else now
    return plan_checks(pollers, now, offline_after_seconds(), interval_seconds())


class PollerFieldError(ValueError):
    """A ``poller_id`` that names no remote poller, or is not an id."""


async def checked_poller_id(body: Any, current: Mapping[str, Any] | None = None) -> int | None:
    """The ``poller_id`` of a probe or path test body: the body's (``null``:
    central), else the stored one of ``current``. ``PollerFieldError`` for
    a value that is not the id of a stored poller."""
    if not isinstance(body, Mapping) or "poller_id" not in body:
        stored = current.get("poller_id") if current is not None else None
        return int(stored) if stored is not None else None
    raw = body.get("poller_id")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise PollerFieldError("poller_id must be the id of a remote poller, or null for this server")
    if await db.get_remote_poller(raw) is None:
        raise PollerFieldError("poller_id names no remote poller")
    return raw


async def central_check_skips() -> set[int]:
    """The pollers whose probes and path tests the central schedulers leave
    alone now. A failure to read the pollers skips none (central runs every
    check, as before pollers existed)."""
    try:
        return (await check_plan()).central_skips()
    except Exception as exc:  # noqa: BLE001 - central runs the checks
        LOGGER.warning("remote pollers: reading the pollers failed: %s", redact_value(str(exc)))
        return set()


def offline_alert_key(poller_id: int) -> str:
    return f"poller:{int(poller_id)}:{OFFLINE_METRIC}"


# ── The central scheduler's split ────────────────────────────────────────────


@dataclass
class RemoteSplit:
    """The hosts a sweep left to remote pollers (``{poller id: host ids}``)
    and whether a poll-now request was queued for them."""

    by_poller: dict[int, list[int]] = field(default_factory=dict)
    names: dict[int, str] = field(default_factory=dict)
    queued: bool = False

    @property
    def count(self) -> int:
        return sum(len(ids) for ids in self.by_poller.values())

    def message(self) -> str:
        """What a manual poll tells its caller; ``""`` with no remote host."""
        if not self.count:
            return ""
        names = ", ".join(sorted(self.names.get(pid, f"poller {pid}") for pid in self.by_poller))
        hosts = "1 host is" if self.count == 1 else f"{self.count} hosts are"
        if self.queued:
            return f"{hosts} polled by a remote poller ({names}): a poll was requested for its next check-in."
        return f"{hosts} polled by a remote poller ({names}) and not polled here."


async def split_remote_targets(
    targets: list[tuple[dict, Any, dict]], *, queue_poll_now: bool
) -> tuple[list[tuple[dict, Any, dict]], RemoteSplit]:
    """The targets the central poller polls, and the ones a remote poller
    polls. ``queue_poll_now`` (a manual poll): ask each poller to poll its
    hosts at its next check-in. A failure to read the assignments leaves
    every target to the central poller (as before pollers existed)."""
    split = RemoteSplit()
    if not targets:
        return targets, split
    try:
        assigned, pollers = await assigned_pollers(t[0] for t in targets)
    except Exception as exc:  # noqa: BLE001 - the sweep goes on as before pollers existed
        LOGGER.warning("remote pollers: reading the assignments failed: %s", redact_value(str(exc)))
        return targets, split
    if not assigned:
        return targets, split
    local = []
    for target in targets:
        poller_id = assigned.get(int(target[0]["id"]))
        if poller_id is None:
            local.append(target)
        else:
            split.by_poller.setdefault(poller_id, []).append(int(target[0]["id"]))
    split.names = {pid: str(pollers[pid]["name"]) for pid in split.by_poller if pid in pollers}
    if queue_poll_now:
        try:
            for poller_id, host_ids in split.by_poller.items():
                await db.queue_remote_poller_poll_now(poller_id, host_ids, MAX_POLL_NOW_HOSTS)
            split.queued = True
        except Exception as exc:  # noqa: BLE001 - the message then says it was not queued
            LOGGER.warning("remote pollers: queueing a poll-now request failed: %s", redact_value(str(exc)))
    return local, split


# ── Poller offline ───────────────────────────────────────────────────────────


def _since_text(epoch: float | None) -> str:
    if epoch is None:
        return "it was created"
    return datetime.fromtimestamp(float(epoch), UTC).strftime("%Y-%m-%d %H:%M UTC")


async def evaluate_offline(
    suppressions: list[dict],
    is_suppressed: Callable[[list[dict], int, str, int | None], bool],
    now: float | None = None,
) -> int:
    """Raise the ``poller_offline`` alert of each enabled poller with hosts
    that has not checked in within ``offline_after_seconds``, and resolve
    the others. The message says where its hosts failed over to. Returns
    how many alerts were raised. Run after each scheduled sweep
    (``netcontrol.routes.monitoring``)."""
    now = time.time() if now is None else now
    hosts = split_by_confirmation(await db.get_all_hosts())[0]
    plan = await poller_plan(hosts, now)
    assigned, pollers = plan.assigned, plan.pollers
    open_rows = await db.list_open_monitoring_alerts_by_metric([OFFLINE_METRIC], include_held=True)
    open_keys = {str(r.get("dedup_key") or "") for r in open_rows}
    threshold = offline_after_seconds()
    by_poller: dict[int, list[int]] = {}
    for host_id, poller_id in assigned.items():
        by_poller.setdefault(poller_id, []).append(host_id)
    host_rows = {int(h["id"]): h for h in hosts}
    cooldown = int(
        str(
            state.MONITORING_CONFIG.get(
                "default_cooldown_minutes", state.MONITORING_DEFAULTS["default_cooldown_minutes"]
            )
        )
    )
    keep: set[str] = set()
    raised = 0
    for poller_id, host_ids in sorted(by_poller.items()):
        poller = pollers[poller_id]
        if poller_state(poller, now, threshold) != STATE_OFFLINE:
            continue
        key = offline_alert_key(poller_id)
        keep.add(key)
        first = host_rows[min(host_ids)]
        group_id = first.get("group_id")
        if key in open_keys or is_suppressed(suppressions, int(first["id"]), OFFLINE_METRIC, group_id):
            continue
        count = len(host_ids)
        route = plan.failover.get(min(host_ids))
        if route is None:
            hosts_text = "1 host it polls has" if count == 1 else f"{count} hosts it polls have"
            outcome = f"{hosts_text} no new poll data (not reported down)"
        else:
            hosts_text = "1 host it polls is" if count == 1 else f"{count} hosts it polls are"
            outcome = f"failover: {hosts_text} {failover_text(route[1], pollers)} until it is back"
        await db.create_monitoring_alert(
            host_id=int(first["id"]),
            poll_id=None,
            alert_type=OFFLINE_ALERT_TYPE,
            metric=OFFLINE_METRIC,
            message=(
                f"Remote poller '{poller['name']}' has not checked in since {_since_text(poller['last_seen_epoch'])}; "
                f"{outcome}"
            ),
            severity="critical",
            value=float(count),
            dedup_key=key,
            hostname=str(first.get("hostname") or ""),
            cooldown_minutes=cooldown,
            hold_acknowledged=True,
        )
        raised += 1
        LOGGER.warning("remote pollers: poller %s is offline (%d hosts): %s", poller["name"], count, outcome)
    for key in open_keys - keep:
        if key.startswith("poller:"):
            await db.resolve_monitoring_alerts(key, "auto-resolved (poller checked in or polls nothing)")
    return raised


async def resolve_offline(poller_id: int) -> None:
    """The poller checked in: its offline alert, if one is open, resolves."""
    await db.resolve_monitoring_alerts(offline_alert_key(poller_id), "auto-resolved (poller checked in)")


# ── The Devices tab ──────────────────────────────────────────────────────────


async def annotate_polls(polls: list[dict], now: float | None = None) -> None:
    """Give each latest-poll row ``poller`` (``{id, name, state,
    last_seen_at, failover}`` of the enabled remote poller assigned the
    host, or None: polled centrally). A row whose poller is offline shows
    why its data is old; ``failover`` (``failover_info``, else None) says
    who polls it while its poller is failed."""
    if not polls:
        return
    now = time.time() if now is None else now
    rows = [{"id": p["host_id"], "group_id": p.get("group_id")} for p in polls if p.get("host_id") is not None]
    try:
        plan = await poller_plan(rows, now)
    except Exception as exc:  # noqa: BLE001 - the list is shown without it
        LOGGER.warning("remote pollers: reading the assignments failed: %s", redact_value(str(exc)))
        return
    threshold = offline_after_seconds()
    for poll in polls:
        host_id = int(poll["host_id"]) if poll.get("host_id") is not None else None
        poller_id = plan.assigned.get(host_id) if host_id is not None else None
        if poller_id is None:
            poll["poller"] = None
            continue
        poller = plan.pollers[poller_id]
        seen = poller.get("last_seen_epoch")
        route = plan.failover.get(host_id) if host_id is not None else None
        poll["poller"] = {
            "id": poller_id,
            "name": poller["name"],
            "state": poller_state(poller, now, threshold),
            "last_seen_at": datetime.fromtimestamp(seen, UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if seen else None,
            "failover": failover_info(route[1], plan.pollers) if route is not None else None,
        }
