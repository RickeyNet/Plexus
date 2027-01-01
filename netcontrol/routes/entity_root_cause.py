"""Down root cause of the entities that integrations collect.

Called by ``netcontrol.routes.topology_availability.record_snapshot_states``
after every stored collection, once the entities' states are recorded. The
entities that are down and the inventory hosts reported down (the host
down sweep, ``netcontrol.routes.monitoring``) are classified with the same
classifier as inventory hosts (``netcontrol.host_reachability
.classify_groups``) over the snapshot's own hierarchy
(``netcontrol.integrations.entity_dependencies``):

- an entity down behind another down entity, or behind a down inventory
  host (the same device, or the host its site sits behind), raises no alert
  of its own; what it is behind is stored on its state row
  (``topology_entity_state.behind_json``) for the Availability page and the
  host down alert's message;
- a root cause's alert names the entities behind it (``notes``); an alert
  stored on an inventory host names only what is in that host's group and
  counts the rest;
- an entity that was stored behind something, is still down and no longer
  behind anything (its parent recovered) raises its own alert now
  (``released``).

The availability state of an entity behind another is recorded as it is
(down): uptime and SLA figures count it down, as for an inventory host
unreachable behind another. Best-effort: a failure is logged and leaves
every alert to be raised as before.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import routes.database as db

from netcontrol import host_reachability
from netcontrol.integrations.entity_dependencies import dependency_graph, entity_key, host_key, host_of_key
from netcontrol.managed_targets import name_hosts, name_hosts_in_group
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.entity_root_cause")

# How many names a root cause's alert lists before "and N more".
NAMES_IN_MESSAGE = 10


@dataclass
class Decision:
    """What the tracker does with this collection's alerts."""

    # (entity_type, entity_id) of the entities down behind something now.
    held: set[tuple[str, str]] = field(default_factory=set)
    # Root causes: the suffix their alert message gets.
    notes: dict[tuple[str, str], str] = field(default_factory=dict)
    # Entities to alert on now: down, stored behind something, no longer.
    released: list[dict] = field(default_factory=list)


# What an alert's text counts instead of naming (see ``name_hosts_in_group``).
OUTSIDE_GROUP = ("other outside this group", "others outside this group")
# The scope of an alert that is not stored on an inventory host: it goes to
# the notification channels only, which an admin sets up; it names everything.
_ANY_GROUP = object()


def _names(rows: Iterable[str]) -> str:
    return name_hosts([{"hostname": name} for name in sorted(rows, key=str.lower)], NAMES_IN_MESSAGE)


async def _down_hosts(entities: list[dict]) -> dict[int, str]:
    """The inventory hosts reported down, by id with their name, when an
    entity of the collection is matched to an inventory host or a host
    could be its upstream; ``{}`` when none is or they cannot be read."""
    if not any(e.get("host_id") for e in entities):
        return {}
    return await reported_down_hosts()


async def reported_down_hosts() -> dict[int, str]:
    """The inventory hosts reported down now (the host down sweep alerts on
    them), by id with their name; ``{}`` when they cannot be read."""
    try:
        # Imported here: monitoring imports the tracker, which imports this.
        from netcontrol.routes.monitoring import _current_host_reachability

        down, _classes = await _current_host_reachability()
    except Exception as exc:  # noqa: BLE001 - the entity alerts go on without it
        LOGGER.warning("entity root cause: inventory hosts not read: %s", type(exc).__name__)
        return {}
    return {
        int(h): str(row.get("hostname") or row.get("ip_address") or f"host {h}")
        for h, row in down.items()
        if row.get("reported")
    }


async def _hosts(
    entities: list[dict], down_hosts: Mapping[int, str], stored: Mapping[tuple[str, str], dict]
) -> dict[int, dict]:
    """The inventory hosts the entities are matched to, the down hosts and
    the hosts stored as what an entity is behind, by id: whose group an
    alert may name (``decide``)."""
    ids = {int(e["host_id"]) for e in entities if e.get("host_id")}
    ids |= set(down_hosts)
    ids |= {int(h) for value in stored.values() for h in value.get("hosts") or []}
    if not ids:
        return {}
    return {int(r["id"]): r for r in await db.get_hosts_by_ids(sorted(ids))}


def decide(
    provider: str,
    snapshot: Mapping[str, Any] | None,
    entities: list[dict],
    down_hosts: Mapping[int, str],
    stored_behind: Mapping[tuple[str, str], dict],
    alerted: Iterable[tuple[str, str]] = (),
    hosts: Mapping[int, Mapping[str, Any]] | None = None,
) -> tuple[Decision, dict[tuple[str, str], dict]]:
    """The decision for one collection and the ``behind_json`` values to
    store. Pure. ``alerted``: the entities whose transition alert this
    collection raises anyway (not released twice). ``hosts``: the inventory
    hosts the entities are matched to and the down hosts, by id
    (``hostname``, ``group_id``). An alert stored on a host names only the
    hosts of its group and the entities matched to one of them; the others
    are counted. An entity on a host missing from ``hosts`` names nothing."""
    hosts = hosts or {}
    by_key = {entity_key(str(e["entity_type"]), str(e["entity_id"])): e for e in entities}
    down = {k for k, e in by_key.items() if e.get("state") == "down"}
    down |= {host_key(h) for h in down_hosts}
    decision = Decision()
    behind_values: dict[tuple[str, str], dict] = {}
    if down:
        ways_in, upstream = dependency_graph(provider, snapshot, entities)
        classes = host_reachability.classify_groups(down, ways_in, upstream=upstream)
    else:
        classes = {}

    def name_of(key: str) -> str:
        host_id = host_of_key(key)
        if host_id is not None:
            return down_hosts.get(host_id) or str((hosts.get(host_id) or {}).get("hostname") or f"host {host_id}")
        entity = by_key.get(key)
        return str(entity.get("name") or entity["entity_id"]) if entity else key

    def group_of(key: str) -> Any:
        host_id = host_of_key(key)
        if host_id is None:
            host_id = (by_key.get(key) or {}).get("host_id")
        row = hosts.get(int(host_id)) if host_id else None
        return row.get("group_id") if row else None

    def scope_of(entity: Mapping[str, Any]) -> Any:
        """The inventory group whose users read the entity's alert."""
        host_id = entity.get("host_id")
        if not host_id:
            return _ANY_GROUP
        group_id = (hosts.get(int(host_id)) or {}).get("group_id")
        # Unknown group: a fresh object equals no group, so nothing is named.
        return object() if group_id is None else group_id

    def described(keys: list[str], scope: Any) -> str:
        if scope is _ANY_GROUP:
            return _names(map(name_of, keys))
        rows = ({"hostname": name_of(k), "group_id": group_of(k)} for k in keys)
        return name_hosts_in_group(rows, scope, NAMES_IN_MESSAGE, OUTSIDE_GROUP)

    for key, cls in classes.items():
        entity = by_key.get(key)
        if entity is None:
            continue  # an inventory host: its own sweep alerts on it
        ident = (str(entity["entity_type"]), str(entity["entity_id"]))
        if cls.root_cause:
            behind = [k for k in cls.unreachable if k in by_key]
            if behind:
                verb = "is" if len(behind) == 1 else "are"
                names = described(behind, scope_of(entity))
                decision.notes[ident] = f"; {len(behind)} behind it {verb} unreachable: {names}"
            continue
        decision.held.add(ident)
        value: dict[str, Any] = {
            "keys": [k for k in cls.behind if k in by_key],
            "names": sorted((name_of(k) for k in cls.behind), key=str.lower),
        }
        behind_hosts = sorted(h for h in (host_of_key(k) for k in cls.behind) if h is not None)
        if behind_hosts:
            value["hosts"] = behind_hosts
        behind_values[ident] = value

    already = set(alerted)
    for ident, before in stored_behind.items():
        entity = by_key.get(entity_key(*ident))
        if entity is None or entity.get("state") != "down" or ident in decision.held or ident in already:
            continue
        scope = scope_of(entity)
        if scope is _ANY_GROUP:
            was_behind = list(before.get("names") or [])
        else:
            keys = [*(before.get("keys") or []), *(host_key(int(h)) for h in before.get("hosts") or [])]
            was_behind = [text] if (text := described(keys, scope)) else []
        decision.released.append({**entity, "old_state": "down", "new_state": "down", "was_behind": was_behind})
    return decision, behind_values


async def evaluate(
    provider: str,
    org_ref: int,
    snapshot: Mapping[str, Any] | None,
    entities: list[dict],
    alerted: Iterable[tuple[str, str]] = (),
) -> Decision:
    """Classify the collection's down entities, store what each is behind
    and return what the tracker does with its alerts. Never raises (an
    empty decision: every alert is raised as before)."""
    try:
        down_hosts = await _down_hosts(entities)
        stored = await db.list_topology_entity_behind(provider, org_ref)
        hosts = await _hosts(entities, down_hosts, stored)
        decision, values = decide(provider, snapshot, entities, down_hosts, stored, alerted, hosts)
        if values or stored:
            await db.set_topology_entities_behind(provider, org_ref, values)
        return decision
    except Exception as exc:  # noqa: BLE001 - the collection is already stored
        LOGGER.warning("entity root cause: %s org %s not evaluated: %s", provider, org_ref, type(exc).__name__)
        return Decision()


async def scope_behind(entities: list[dict], readable: frozenset[int] | None) -> None:
    """Keep in each entity's ``behind`` (the availability summary's
    ``{keys, names, hosts}``) only the root causes a caller who reads the
    ``readable`` hosts may see: an inventory host it reads, an entity matched
    to one. The rest are counted in ``names`` ("2 others outside your
    groups"), never named. ``readable`` None (every host): unchanged."""
    if readable is None:
        return
    rows = [e for e in entities if e.get("behind")]
    if not rows:
        return

    def hosts_of(behind: Mapping[str, Any]) -> set[int]:
        found = {int(h) for h in behind.get("hosts") or []}
        return found | {h for h in map(host_of_key, behind.get("keys") or []) if h is not None}

    sources = {(str(e["provider"]), int(e["org_ref"])) for e in rows if e["behind"].get("keys")}
    known: dict[tuple[str, int, str], dict] = {}
    for provider, org_ref in sorted(sources):
        for state in await db.list_topology_entity_states(provider, org_ref):
            known[(provider, org_ref, entity_key(str(state["entity_type"]), str(state["entity_id"])))] = state
    wanted = sorted({h for e in rows for h in hosts_of(e["behind"]) if h in readable})
    hostnames = {
        int(h["id"]): str(h.get("hostname") or h.get("ip_address") or "") for h in await db.get_hosts_by_ids(wanted)
    }
    for entity in rows:
        behind = entity["behind"]
        keys, names = [], []
        for key in behind.get("keys") or []:
            host_id = host_of_key(key)
            if host_id is not None:
                if host_id in hostnames:
                    keys.append(key)
                continue
            row = known.get((str(entity["provider"]), int(entity["org_ref"]), key))
            if row and row.get("host_id") is not None and int(row["host_id"]) in readable:
                keys.append(key)
                names.append(str(row.get("name") or row["entity_id"]))
        hosts = sorted(h for h in hosts_of(behind) if h in hostnames)
        stored_hosts = {int(h) for h in behind.get("hosts") or []}
        names.extend(hostnames[h] for h in hosts)
        # The stored names are those of every root cause, entities and hosts.
        hidden = len(behind.get("names") or []) - len(names)
        names.sort(key=str.lower)
        if hidden > 0:
            names.append(f"{hidden} {'other' if hidden == 1 else 'others'} outside your groups")
        entity["behind"] = {
            "keys": keys,
            "names": names,
            "hosts": [h for h in hosts if h in stored_hosts],
        }
