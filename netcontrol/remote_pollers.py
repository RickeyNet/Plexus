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
polls anything. Its hosts get no poll rows meanwhile, so the host down
logic, which reads failed polls, never reports them down: no data is not
down.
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


async def assigned_pollers(hosts: Iterable[Mapping[str, Any]]) -> tuple[dict[int, int], dict[int, dict]]:
    """``effective_pollers`` of these hosts from the stored assignments, and
    every poller by id."""
    groups, own, pollers = await db.get_poller_assignment_rows()
    enabled = [pid for pid, p in pollers.items() if p["enabled"]]
    return effective_pollers(hosts, groups, own, enabled), pollers


def offline_after_seconds(config: Mapping[str, Any] | None = None) -> float:
    """How long an enabled poller may go without a check-in before it is
    offline: ``poller_offline_after_intervals`` global poll intervals, at
    least ``MIN_OFFLINE_SECONDS``."""
    config = state.MONITORING_CONFIG if config is None else config
    defaults = state.MONITORING_DEFAULTS
    interval = float(str(config.get("interval_seconds", defaults["interval_seconds"])))
    cycles = float(str(config.get("poller_offline_after_intervals", defaults["poller_offline_after_intervals"])))
    return max(MIN_OFFLINE_SECONDS, interval * cycles)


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
    the others. Returns how many alerts were raised. Run after each
    scheduled sweep (``netcontrol.routes.monitoring``)."""
    now = time.time() if now is None else now
    hosts = split_by_confirmation(await db.get_all_hosts())[0]
    assigned, pollers = await assigned_pollers(hosts)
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
        hosts_text = "1 host it polls has" if count == 1 else f"{count} hosts it polls have"
        await db.create_monitoring_alert(
            host_id=int(first["id"]),
            poll_id=None,
            alert_type=OFFLINE_ALERT_TYPE,
            metric=OFFLINE_METRIC,
            message=(
                f"Remote poller '{poller['name']}' has not checked in since {_since_text(poller['last_seen_epoch'])}; "
                f"{hosts_text} no new poll data (not reported down)"
            ),
            severity="critical",
            value=float(count),
            dedup_key=key,
            hostname=str(first.get("hostname") or ""),
            cooldown_minutes=cooldown,
            hold_acknowledged=True,
        )
        raised += 1
        LOGGER.warning("remote pollers: poller %s is offline (%d hosts)", poller["name"], count)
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
    last_seen_at}`` of the enabled remote poller that polls the host, or
    None: polled centrally). A row whose poller is offline shows why its
    data is old."""
    if not polls:
        return
    try:
        groups, own, pollers = await db.get_poller_assignment_rows()
    except Exception as exc:  # noqa: BLE001 - the list is shown without it
        LOGGER.warning("remote pollers: reading the assignments failed: %s", redact_value(str(exc)))
        return
    rows = [{"id": p["host_id"], "group_id": p.get("group_id")} for p in polls if p.get("host_id") is not None]
    assigned = effective_pollers(rows, groups, own, [pid for pid, p in pollers.items() if p["enabled"]])
    now = time.time() if now is None else now
    threshold = offline_after_seconds()
    for poll in polls:
        poller_id = assigned.get(int(poll["host_id"])) if poll.get("host_id") is not None else None
        if poller_id is None:
            poll["poller"] = None
            continue
        poller = pollers[poller_id]
        seen = poller.get("last_seen_epoch")
        poll["poller"] = {
            "id": poller_id,
            "name": poller["name"],
            "state": poller_state(poller, now, threshold),
            "last_seen_at": datetime.fromtimestamp(seen, UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if seen else None,
        }
