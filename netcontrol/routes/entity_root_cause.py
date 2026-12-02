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
- a root cause's alert names the entities behind it (``notes``);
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
from netcontrol.managed_targets import name_hosts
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


def _names(rows: Iterable[str]) -> str:
    return name_hosts([{"hostname": name} for name in sorted(rows, key=str.lower)], NAMES_IN_MESSAGE)


async def _down_hosts(entities: list[dict]) -> dict[int, str]:
    """The inventory hosts reported down, by id with their name, when an
    entity of the collection is matched to an inventory host or a host
    could be its upstream; ``{}`` when none is or they cannot be read."""
    if not any(e.get("host_id") for e in entities):
        return {}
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


def decide(
    provider: str,
    snapshot: Mapping[str, Any] | None,
    entities: list[dict],
    down_hosts: Mapping[int, str],
    stored_behind: Mapping[tuple[str, str], dict],
    alerted: Iterable[tuple[str, str]] = (),
) -> tuple[Decision, dict[tuple[str, str], dict]]:
    """The decision for one collection and the ``behind_json`` values to
    store. Pure. ``alerted``: the entities whose transition alert this
    collection raises anyway (not released twice)."""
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
            return down_hosts.get(host_id, f"host {host_id}")
        return str(by_key[key].get("name") or by_key[key]["entity_id"])

    for key, cls in classes.items():
        entity = by_key.get(key)
        if entity is None:
            continue  # an inventory host: its own sweep alerts on it
        ident = (str(entity["entity_type"]), str(entity["entity_id"]))
        if cls.root_cause:
            behind = [k for k in cls.unreachable if k in by_key]
            if behind:
                verb = "is" if len(behind) == 1 else "are"
                decision.notes[ident] = f"; {len(behind)} behind it {verb} unreachable: {_names(map(name_of, behind))}"
            continue
        decision.held.add(ident)
        value: dict[str, Any] = {
            "keys": [k for k in cls.behind if k in by_key],
            "names": sorted((name_of(k) for k in cls.behind), key=str.lower),
        }
        hosts = sorted(h for h in (host_of_key(k) for k in cls.behind) if h is not None)
        if hosts:
            value["hosts"] = hosts
        behind_values[ident] = value

    already = set(alerted)
    for ident, before in stored_behind.items():
        entity = by_key.get(entity_key(*ident))
        if entity is None or entity.get("state") != "down" or ident in decision.held or ident in already:
            continue
        decision.released.append(
            {**entity, "old_state": "down", "new_state": "down", "was_behind": list(before.get("names") or [])}
        )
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
        decision, values = decide(provider, snapshot, entities, down_hosts, stored, alerted)
        if values or stored:
            await db.set_topology_entities_behind(provider, org_ref, values)
        return decision
    except Exception as exc:  # noqa: BLE001 - the collection is already stored
        LOGGER.warning("entity root cause: %s org %s not evaluated: %s", provider, org_ref, type(exc).__name__)
        return Decision()
