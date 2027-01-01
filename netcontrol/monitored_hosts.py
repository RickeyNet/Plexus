"""The monitoring mode of inventory hosts put to work: which hosts are not
polled, the state of a ``source`` host from its topology entity, and the
host to topology source links (``netcontrol.monitoring_mode`` has the rules,
``routes.db.monitoring_modes`` the storage).

**Source state.** A ``source`` host is never polled. Its state is the
``topology_entity_state`` device row its link names (provider, source,
device id), whatever the provider (Meraki, Cato, FMC, Panorama, Appgate,
OPNsense, AWS, Azure, GCP): ``up`` and ``degraded`` show up (``degraded``
is available, as in the availability tracker), ``down`` shows down since
the entity's ``state_since``, ``unknown`` (or an entity missing from the
last collection) shows neither. A ``source`` host with no link, or a link
to an entity no longer stored, is treated as ``off``.

**Dashboard.** ``apply_to_dashboard`` turns the latest-poll rows into what
the dashboard counts: an ``off`` host (and a ``source`` host with no state)
is dropped, a ``source`` host gets one row from its entity.

**One host.** ``host_context`` is what the alert detail page shows of an
alert's host: its inventory record, its mode, what monitors it, and the
topology source device it is linked to (any mode, not only ``source``).

**Links.** The source import links each host it adds or finds
(``netcontrol.routes.source_import``). ``backfill_source_links`` links the
hosts added before links existed, best effort, to a device entity of the
stored collections: the entity the collection itself matched to the host
(``host_id``), else the one device with the host's address, else the one
with its name. It runs at every import (for that source) and as an admin
action (``POST /api/sources/link-inventory-hosts``, every source). It never
changes a host's mode and never replaces a link.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import routes.database as db

from netcontrol import monitoring_mode as modes, remote_pollers
from netcontrol.integrations.provider_keys import FABRIC_PROVIDERS
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.monitored_hosts")

SourceKey = tuple[str, int, str]

# The poll columns a ``source`` host's dashboard row leaves empty: they are
# a poll's, and a source host is not polled.
_POLL_METRIC_KEYS = (
    "cpu_percent",
    "memory_percent",
    "memory_used_mb",
    "memory_total_mb",
    "uptime_seconds",
    "if_up_count",
    "if_down_count",
    "if_admin_down",
    "vpn_tunnels_up",
    "vpn_tunnels_down",
    "route_count",
    "response_time_ms",
    "packet_loss_pct",
    "icmp_alive",
    "icmp_rtt_ms",
)


def describe(row: Mapping[str, Any]) -> dict[str, Any]:
    """The mode fields of a host row that carries ``host_monitoring_mode``
    and ``group_monitoring_mode`` (or ``monitoring_mode`` for the host's
    own): ``monitoring_mode`` (its own, None: inherit),
    ``effective_monitoring_mode``, ``monitoring_mode_source`` (``host``,
    ``group``, or ``kind``: the row's ``kind_off``) and ``source_linked``."""
    own = modes.stored_mode(row.get("host_monitoring_mode", row.get("monitoring_mode")))
    effective, origin = modes.effective_mode(own, row.get("group_monitoring_mode"), row.get("kind_off"))
    return {
        "monitoring_mode": own,
        "effective_monitoring_mode": effective,
        "monitoring_mode_source": origin,
        "source_linked": modes.has_source_link(row),
    }


def annotate_group_hosts(hosts: Iterable[dict], group_mode: object) -> None:
    """Give each inventory host row of a group the fields of ``describe``."""
    for host in hosts:
        host.update(describe({**host, "group_monitoring_mode": group_mode}))
        host.pop("kind_off", None)


async def entity_states(keys: Iterable[SourceKey]) -> dict[SourceKey, dict]:
    """The stored device entity state of each source link, by link."""
    wanted = set(keys)
    if not wanted:
        return {}
    found: dict[SourceKey, dict] = {}
    for provider in sorted({k[0] for k in wanted}):
        for row in await db.list_topology_entity_states(provider, entity_type="device"):
            key = (str(row["provider"]), int(row["org_ref"]), str(row["entity_id"]))
            if key in wanted:
                found[key] = row
    return found


def source_view(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """What a ``source`` host shows of its entity: its provider, source
    name, state, since when, and the last collection that saw it."""
    if row is None:
        return None
    state = "unknown" if row.get("missing") else str(row.get("state") or "unknown")
    return {
        "provider": str(row.get("provider") or ""),
        "org_ref": row.get("org_ref"),
        "org_name": str(row.get("org_name") or ""),
        "device_id": str(row.get("entity_id") or ""),
        "name": str(row.get("name") or ""),
        "state": state,
        "raw_status": str(row.get("raw_status") or ""),
        "state_since": row.get("state_since"),
        "last_collected_at": row.get("last_seen"),
        "missing": bool(row.get("missing")),
    }


def _apply_source_state(poll: dict, view: dict | None) -> None:
    """Set a ``source`` host's row from its entity (``source_view``)."""
    poll["source"] = view
    state = view["state"] if view else "unknown"
    poll["poll_status"] = modes.entity_poll_status(state)
    poll["poll_error"] = ""
    poll["polled_at"] = view["last_collected_at"] if view else None
    down = state == "down"
    poll.update(
        reachability="down" if down else "",
        down_since=view["state_since"] if down and view else None,
        unreachable_behind=[],
    )


async def annotate_polls(polls: list[dict]) -> None:
    """Give each latest-poll row (``routes.db.monitoring.get_latest_monitoring_polls``)
    the fields of ``describe`` and, for a ``source`` host, ``source`` (its
    entity, ``source_view``; None: no link or no stored entity), its
    ``poll_status`` and ``polled_at`` from it, and ``reachability``
    ``down`` when its entity is down. Other rows get ``source`` None."""
    sources: dict[int, SourceKey] = {}
    for poll in polls:
        poll.update(describe(poll))
        poll.pop("host_monitoring_mode", None)
        poll.pop("group_monitoring_mode", None)
        poll.pop("kind_off", None)
        poll.setdefault("monitored_by", None)
        key = modes.source_key(poll)
        if poll["effective_monitoring_mode"] == modes.MODE_SOURCE and key is not None:
            sources[int(poll["host_id"])] = key
    states: dict[SourceKey, dict] = {}
    if sources:
        try:
            states = await entity_states(sources.values())
        except Exception as exc:  # noqa: BLE001 - the list is shown without the source state
            LOGGER.warning("monitored hosts: reading the source states failed: %s", redact_value(str(exc)))
    for poll in polls:
        if poll["effective_monitoring_mode"] != modes.MODE_SOURCE:
            poll["source"] = None
            continue
        key = sources.get(int(poll["host_id"]))
        _apply_source_state(poll, source_view(states.get(key)) if key else None)
        for metric in _POLL_METRIC_KEYS:
            poll[metric] = None


async def apply_to_dashboard(polls: list[dict], *, group_ids: Iterable[int] | None = None) -> list[dict]:
    """The dashboard's device rows: the latest-poll rows of the polled
    hosts, plus one row per ``source`` host with a stored entity state
    (its ``poll_status``, ``reachability`` and ``down_since`` from the
    entity). ``off`` hosts, ``source`` hosts with no state and those whose
    entity a rule marks as not monitored are left out: they are not monitored, so they are neither up nor down.
    ``group_ids``: the caller's object scope."""
    try:
        hosts = await db.get_monitoring_mode_hosts(group_ids=group_ids)
    except Exception as exc:  # noqa: BLE001 - the dashboard as before modes existed
        LOGGER.warning("monitored hosts: reading the monitoring modes failed: %s", redact_value(str(exc)))
        return polls
    by_id = {int(h["host_id"]): h for h in hosts}
    effective = {host_id: describe(h)["effective_monitoring_mode"] for host_id, h in by_id.items()}
    out = [p for p in polls if modes.is_polled(effective.get(int(p.get("host_id") or 0), modes.DEFAULT_MODE))]
    linked = {
        host_id: key
        for host_id, h in by_id.items()
        if effective[host_id] == modes.MODE_SOURCE and (key := modes.source_key(h)) is not None
    }
    if not linked:
        return out
    try:
        states = await entity_states(linked.values())
        rules = await db.load_topology_mute_index()
    except Exception as exc:  # noqa: BLE001 - the dashboard without the source hosts
        LOGGER.warning("monitored hosts: reading the source states failed: %s", redact_value(str(exc)))
        return out
    for host_id, key in linked.items():
        entity = states.get(key)
        view = source_view(entity)
        if view is None or (entity and rules.match_rule(entity)):
            continue
        host = by_id[host_id]
        row: dict[str, Any] = {
            "host_id": host_id,
            "hostname": host.get("hostname"),
            "ip_address": host.get("ip_address"),
            "device_type": host.get("device_type"),
            "group_id": host.get("group_id"),
            "group_name": host.get("group_name"),
            "monitoring_mode": modes.MODE_SOURCE,
            "monitored_by": modes.BY_SOURCE,
            **dict.fromkeys(_POLL_METRIC_KEYS),
        }
        _apply_source_state(row, view)
        out.append(row)
    out.sort(key=lambda r: (str(r.get("hostname") or ""), int(r.get("host_id") or 0)))
    return out


_UNPOLLED_KEYS = ("host_id", "hostname", "ip_address", "device_type", "group_id", "group_name")


async def unpolled_dashboard_rows(unpolled: list[dict], *, group_ids: Iterable[int] | None = None) -> list[dict]:
    """The dashboard rows of the hosts that have no poll yet (``unpolled``:
    rows of ``get_latest_monitoring_polls(all_hosts=True)`` without a poll),
    each with only its identity, so a panel can show it as Unknown. ``off``
    hosts are left out like ``apply_to_dashboard`` does; a ``source`` host
    is already listed with its entity state."""
    rows = await apply_to_dashboard(unpolled, group_ids=group_ids)
    return [
        {key: row.get(key) for key in _UNPOLLED_KEYS}
        for row in rows
        if row.get("monitored_by") != modes.BY_SOURCE and row.get("monitoring_mode") != modes.MODE_SOURCE
    ]


async def host_context(host_id: int) -> dict[str, Any] | None:
    """One inventory host as the alert detail page shows it, or None when
    the host row is gone: ``host_id``, ``hostname``, ``ip_address``,
    ``device_type``, ``group_id``, ``group_name``, the fields of
    ``describe``, ``monitored_by``, ``poller`` (the remote poller that
    polls it, ``remote_pollers.annotate_polls``; None: none) and ``source``
    (``source_view`` of the topology device it is linked to, whatever its
    mode; None with no link or no stored state). A failure reading the
    entity state leaves ``source`` None."""
    rows = await db.get_monitoring_mode_hosts(host_ids=[int(host_id)])
    if not rows:
        return None
    row = rows[0]
    mode = describe(row)
    remote = bool(row.get("remote"))
    host: dict[str, Any] = {
        "host_id": int(row["host_id"]),
        "hostname": row.get("hostname"),
        "ip_address": row.get("ip_address"),
        "device_type": row.get("device_type"),
        "group_id": row.get("group_id"),
        "group_name": row.get("group_name"),
        **mode,
        "monitored_by": modes.monitored_by(mode["effective_monitoring_mode"], remote=remote),
        "poller": None,
        "source": None,
    }
    key = modes.source_key(row)
    if key is not None:
        try:
            states = await entity_states([key])
        except Exception as exc:  # noqa: BLE001 - the host is shown without its source state
            LOGGER.warning("monitored hosts: reading the source state failed: %s", redact_value(str(exc)))
            states = {}
        host["source"] = source_view(states.get(key))
    if remote:
        await remote_pollers.annotate_polls([host])
    return host


async def not_polled_summary(host_ids: Iterable[int] | None = None) -> dict[str, Any]:
    """How many hosts (of ``host_ids``) a sweep leaves out for their mode:
    ``{"source": n, "off": n, "message": text}`` (``message`` ``""`` with
    none). Never raises."""
    try:
        rows = await db.get_monitoring_mode_hosts(host_ids=host_ids)
    except Exception as exc:  # noqa: BLE001 - the sweep goes on without the count
        LOGGER.warning("monitored hosts: reading the monitoring modes failed: %s", redact_value(str(exc)))
        rows = []
    counts = {modes.MODE_SOURCE: 0, modes.MODE_OFF: 0}
    for row in rows:
        mode = describe(row)["effective_monitoring_mode"]
        if mode in counts:
            counts[mode] += 1
    parts = []
    if counts[modes.MODE_SOURCE]:
        n = counts[modes.MODE_SOURCE]
        parts.append(f"{n} {'host takes' if n == 1 else 'hosts take'} their state from a topology source")
    if counts[modes.MODE_OFF]:
        n = counts[modes.MODE_OFF]
        parts.append(f"{n} {'host is' if n == 1 else 'hosts are'} not monitored (monitoring off)")
    message = ("Not polled: " + "; ".join(parts) + ".") if parts else ""
    return {"source": counts[modes.MODE_SOURCE], "off": counts[modes.MODE_OFF], "message": message}


# ── Source links ─────────────────────────────────────────────────────────────


def match_source_entity(host: Mapping[str, Any], entities: list[dict]) -> dict | None:
    """The device entity a host is, best effort (see the module docstring):
    the one the collection matched to it, else the only one with its
    address, else the only one with its name. Pure."""
    host_id = int(host["host_id"])
    by_host = [e for e in entities if e.get("host_id") is not None and int(e["host_id"]) == host_id]
    if len(by_host) == 1:
        return by_host[0]
    ip = str(host.get("ip_address") or "").strip()
    if ip:
        by_ip = [e for e in entities if str((e.get("meta") or {}).get("ip") or "").strip() == ip]
        if len(by_ip) == 1:
            return by_ip[0]
    name = str(host.get("hostname") or "").strip().lower()
    if name:
        by_name = [e for e in entities if str(e.get("name") or "").strip().lower() == name]
        if len(by_name) == 1:
            return by_name[0]
    return None


async def backfill_source_links(org_ref: int | None = None) -> dict[str, int]:
    """Link the hosts with no source link to a device entity of the stored
    collections (``org_ref``: of that source only). Returns ``{"checked",
    "linked"}``: the hosts with no link, and how many were linked."""
    # A Manager's names and system IPs may recur in unrelated fabrics.
    # Only an explicit import can establish a link to one of its UUIDs.
    entities = [
        e for e in await db.list_topology_entity_states(org_ref=org_ref, entity_type="device")
        if not e.get("missing") and e.get("provider") not in FABRIC_PROVIDERS
    ]
    unlinked = [h for h in await db.get_monitoring_mode_hosts() if not modes.has_source_link(h)]
    linked = 0
    if entities:
        for host in unlinked:
            entity = match_source_entity(host, entities)
            if entity is None:
                continue
            await db.set_host_source_link(
                int(host["host_id"]), str(entity["provider"]), int(entity["org_ref"]), str(entity["entity_id"])
            )
            linked += 1
    return {"checked": len(unlinked), "linked": linked}
