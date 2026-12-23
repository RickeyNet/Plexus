"""The alerts of endpoint tracking: a watched MAC address that appears or
moves, and an address never seen before where a new-address rule looks
(docs/network-tools.md, "Watch an address").

``evaluate`` judges the stored tables after a collection has finished (the
MAC tracking schedule, **Collect Now**, topology discovery, the SSH
inventory collection, a Meraki collection), never in the middle of one: an
address is in the table of every switch on its way, and only the tables of
all of them say which port it is on (``netcontrol.endpoint_tracking``).

Each alert is about the address (``subject_kind`` ``endpoint``, ref the
address), not the switch it was seen on, so a switch does not turn unhealthy
over a device plugged into it. Nothing resolves it: it reports an event, and
an operator closes it. Suppressions and maintenance windows of the switch
apply; what they hold back is not raised later.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol import endpoint_tracking as et
from netcontrol.interface_rules import normalize_interface_name
from netcontrol.routes.topology_availability import alert_suppressed, deliver_alert
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.endpoint_watch")

SUBJECT_KIND = "endpoint"
WATCH_ALERT_TYPE, NEW_ALERT_TYPE = "watched_address", "new_address"
METRICS = {et.APPEARED: "mac_appeared", et.MOVED: "mac_moved"}
NEW_METRIC = "new_mac"
# The new-address alerts of one rule in one pass; one more names the rest.
MAX_NEW_ALERTS = 20
# The table of a switch not read for two intervals says nothing about now;
# with no schedule on (tables read by hand), one older than a day.
_MIN_FRESH, _UNSCHEDULED_FRESH = timedelta(hours=2), timedelta(days=1)
# A Meraki client was there at its organization's last collection when it was
# active this shortly before the newest activity of any client.
_MERAKI_ACTIVE = timedelta(hours=1)

_lock = asyncio.Lock()


def watch_key(watch_id: int) -> str:
    return f"macwatch:{watch_id}:"


def rule_key(rule_id: int) -> str:
    return f"newmac:{rule_id}:"


# ── Where the addresses are ──────────────────────────────────────────────────


def fresh_for() -> timedelta:
    """How long a stored MAC or ARP entry says something about now (also the
    window of ``netcontrol/ipam_live_conflicts.py``)."""
    intervals = [
        int(cfg.get("interval_seconds") or 0)
        for cfg in (state.MAC_TRACKING_CONFIG, state.TOPOLOGY_DISCOVERY_CONFIG)
        if cfg.get("enabled")
    ]
    return max(_MIN_FRESH, timedelta(seconds=2 * max(intervals))) if intervals else _UNSCHEDULED_FRESH


async def locate(macs: Iterable[str], now: datetime) -> dict[str, list[et.Location]]:
    """Every place each address is seen at now."""
    from netcontrol.routes.topology_monitoring import link_ends  # a cycle through routes.monitoring

    wanted = set(macs)
    if not wanted:
        return {}
    hosts, clients = await db.get_mac_locations(wanted)
    links = {
        (host_id, normalize_interface_name(port))
        for link in (await db.list_switch_links() if hosts else [])
        for host_id, port in link_ends(link)
    }
    fresh = fresh_for()
    found: dict[str, list[et.Location]] = {}
    for row in hosts:
        port = (int(row["host_id"]), normalize_interface_name(str(row["port_name"] or "")))
        at = et.host_location(row, uplink=int(row["port_macs"]) > et.UPLINK_MAC_THRESHOLD or port in links)
        if now - at.last_seen <= fresh:
            found.setdefault(row["mac_address"], []).append(at)
    for row in clients:
        at, newest = et.meraki_location(row), et.as_time(row["newest"])
        active = newest is not None and newest - at.last_seen <= _MERAKI_ACTIVE
        if active and now - at.last_seen <= max(fresh, _UNSCHEDULED_FRESH):
            found.setdefault(row["mac_address"], []).append(at)
    return found


async def starting_state(mac: str, now: datetime) -> dict[str, Any]:
    """The state of a watch that starts now: where the address is, when it is
    on the network already (which is no appearance)."""
    at = et.best_location((await locate([mac], now)).get(mac, ()))
    return et.judge_watch({}, at, now)[1]


# ── Alerts ───────────────────────────────────────────────────────────────────


async def _raise(
    *, at: et.Location | None, alert_type: str, metric: str, message: str, severity: str, key: str, ref: str, name: str
) -> bool:
    host = {"id": at.host_id, "group_id": at.group_id} if at and at.host_id else None
    if await alert_suppressed(host, metric):
        return False
    await deliver_alert(
        host_id=None,
        name=name,
        alert_type=alert_type,
        metric=metric,
        message=message,
        severity=severity,
        dedup_key=key,
        subject_kind=SUBJECT_KIND,
        subject_ref=ref,
        subject_name=name,
    )
    return True


async def _judge_watch(watch: Mapping[str, Any], places: list[et.Location], now: datetime) -> int:
    at = et.best_location(places, str(watch["location_key"]))
    event, changes = et.judge_watch(watch, at, now)
    raised = 0
    if at is not None and event and watch["alert_appears" if event == et.APPEARED else "alert_moves"]:
        mac, name = str(watch["mac_address"]), str(watch["name"])
        if event == et.MOVED:
            text = f"Watched address {name} ({mac}) moved from {watch['location_text']} to {at.sentence}."
        else:
            where = f"on the uplink {at.sentence}; its own port is not known" if at.uplink else f"on {at.sentence}"
            text = f"Watched address {name} ({mac}) appeared {where}."
            if watch["last_seen_at"]:
                text += f" It was last seen on {watch['location_text']}."
        raised = await _raise(
            at=at,
            alert_type=WATCH_ALERT_TYPE,
            metric=METRICS[event],
            message=text,
            severity=str(watch["severity"]),
            # One open alert per place: the next move is a new alert.
            key=f"{watch_key(watch['id'])}{event}:{at.key}",
            ref=mac,
            name=name,
        )
    await db.update_mac_watch(int(watch["id"]), changes)
    return int(raised)


async def _judge_rule(
    rule: Mapping[str, Any], pending: list[dict], known: list[dict], places: Mapping[str, list[et.Location]]
) -> int:
    found = et.new_addresses(rule, pending, known)
    raised = 0
    lines: list[tuple[str, str, et.Location | None]] = []
    for mac, sighting in found.items():
        in_scope = [
            at
            for at in places.get(mac, ())
            if et.rule_covers({**rule, "vlans": []}, {"host_id": at.host_id, "group_id": at.group_id})
        ]
        at = et.best_location(in_scope)
        where = at.sentence if at else str(sighting.get("hostname") or "a Meraki network")
        lines.append((mac, where, at))
    for mac, where, at in lines[:MAX_NEW_ALERTS]:
        raised += await _raise(
            at=at,
            alert_type=NEW_ALERT_TYPE,
            metric=NEW_METRIC,
            message=f"New address {mac} on {where}. The rule {rule['name']} had never seen it before.",
            severity=str(rule["severity"]),
            key=f"{rule_key(rule['id'])}{mac}",
            ref=mac,
            name=mac,
        )
    rest = lines[MAX_NEW_ALERTS:]
    if rest:
        named = "; ".join(f"{mac} on {where}" for mac, where, _ in rest[:10])
        raised += await _raise(
            at=None,
            alert_type=NEW_ALERT_TYPE,
            metric=NEW_METRIC,
            message=f"{len(rest)} more new addresses in the same pass (rule {rule['name']}): {named}"
            + ("; and others." if len(rest) > 10 else "."),
            severity=str(rule["severity"]),
            key=f"{rule_key(rule['id'])}more",
            ref=f"rule:{rule['id']}",
            name=f"{len(rest)} more new addresses",
        )
    return raised


async def evaluate(now: datetime | None = None) -> int:
    """Judge the watch list and the new-address rules against the stored
    tables; returns the alerts raised. A watch or rule that fails is logged
    and judged again by the next pass: every alert has a key of its own, so
    one raised twice counts once."""
    now = now or datetime.now(UTC)
    async with _lock:
        watches = await db.list_mac_watches()
        pending = await db.list_pending_addresses()
        rules = [
            rule
            for rule in (await db.list_mac_new_rules() if pending else [])
            if rule["enabled"] and (et.as_time(rule["learn_until"]) or now) <= now
        ]
        new_macs = {row["mac_address"] for row in pending} if rules else set()
        places = await locate({watch["mac_address"] for watch in watches} | new_macs, now)
        raised = 0
        for watch in watches:
            try:
                raised += await _judge_watch(watch, places.get(watch["mac_address"], []), now)
            except Exception as exc:  # noqa: BLE001 - the other addresses are still judged
                LOGGER.warning("endpoint watch: watch %s failed: %s", watch["id"], type(exc).__name__)
        known = await db.get_known_addresses(new_macs)
        failed = False
        for rule in rules:
            try:
                raised += await _judge_rule(rule, pending, known, places)
            except Exception as exc:  # noqa: BLE001 - the other rules are still judged
                failed = True
                LOGGER.warning("endpoint watch: rule %s failed: %s", rule["id"], type(exc).__name__)
        if not failed:
            await db.clear_pending_addresses(row["id"] for row in pending)
        return raised


async def after_collection() -> None:
    """``evaluate`` at the end of a collection, which it never fails."""
    try:
        await evaluate()
    except Exception as exc:  # noqa: BLE001 - the tables are stored either way
        LOGGER.warning("endpoint watch: pass failed: %s", type(exc).__name__)
