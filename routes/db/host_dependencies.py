"""Down root cause beyond the neighbor links: storage only (the classifier
is ``netcontrol.host_reachability``, the API
``netcontrol.routes.host_dependencies``, the entity side
``netcontrol.routes.entity_root_cause``).

Tables (migration 0159):

- ``host_dependencies``: the manual "depends on" parents of a host. A
  parent is one more way in to the host for the root cause classifier.
- ``group_dependencies``: the parents of every host of a group that has
  none of its own (a remote site behind one WAN router). A parent host in
  the group itself does not depend on itself.
- ``topology_entity_state.behind_json``: for an API-collected entity down
  behind another down entity or a down inventory host, ``{"keys": [...],
  "names": [...], "hosts": [...]}`` (the root causes' ``<type>:<id>``
  keys, their names, the inventory host ids); ``''`` otherwise.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "count_topology_entities_behind_hosts",
    "get_effective_host_parents",
    "get_group_dependency_parents",
    "get_host_dependency_children",
    "get_host_dependency_parents",
    "list_open_monitoring_alert_metrics",
    "list_topology_entity_behind",
    "parse_behind",
    "set_group_dependencies",
    "set_host_dependencies",
    "set_topology_entities_behind",
]

_PARENT_COLUMNS = "h.id, h.hostname, h.ip_address, h.group_id"


def _parent_rows(rows: list[dict]) -> list[dict]:
    return [
        {
            "id": int(r["id"]),
            "hostname": str(r.get("hostname") or ""),
            "ip_address": str(r.get("ip_address") or ""),
            "group_id": int(r["group_id"]) if r.get("group_id") is not None else None,
        }
        for r in rows
    ]


async def get_host_dependency_parents(host_id: int) -> list[dict]:
    """The hosts ``host_id`` itself depends on, by name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT {_PARENT_COLUMNS} FROM host_dependencies d
                JOIN hosts h ON h.id = d.parent_host_id
                WHERE d.host_id = ? ORDER BY LOWER(h.hostname), h.id""",
            (int(host_id),),
        )
        return _parent_rows(rows_to_list(await cursor.fetchall()))
    finally:
        await db.close()


async def get_group_dependency_parents(group_id: int) -> list[dict]:
    """The hosts every host of group ``group_id`` depends on, by name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT {_PARENT_COLUMNS} FROM group_dependencies d
                JOIN hosts h ON h.id = d.parent_host_id
                WHERE d.group_id = ? ORDER BY LOWER(h.hostname), h.id""",
            (int(group_id),),
        )
        return _parent_rows(rows_to_list(await cursor.fetchall()))
    finally:
        await db.close()


async def get_host_dependency_children(host_id: int) -> dict[str, list[dict]]:
    """What depends on ``host_id``: ``{"hosts": [...], "groups": [{"id",
    "name"}]}`` (the hosts that name it themselves, the groups whose hosts
    depend on it)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT {_PARENT_COLUMNS} FROM host_dependencies d
                JOIN hosts h ON h.id = d.host_id
                WHERE d.parent_host_id = ? ORDER BY LOWER(h.hostname), h.id""",
            (int(host_id),),
        )
        hosts = _parent_rows(rows_to_list(await cursor.fetchall()))
        cursor = await db.execute(
            """SELECT g.id, g.name FROM group_dependencies d
               JOIN inventory_groups g ON g.id = d.group_id
               WHERE d.parent_host_id = ? ORDER BY LOWER(g.name), g.id""",
            (int(host_id),),
        )
        groups = [{"id": int(r["id"]), "name": str(r["name"] or "")} for r in rows_to_list(await cursor.fetchall())]
        return {"hosts": hosts, "groups": groups}
    finally:
        await db.close()


async def _replace(table: str, column: str, owner: int, parent_ids: Iterable[int]) -> None:
    wanted = sorted({int(p) for p in parent_ids})
    db = await _dbcore.get_db()
    try:
        await db.execute(f"DELETE FROM {table} WHERE {column} = ?", (int(owner),))  # nosec B608 - fixed names
        if wanted:
            await db.executemany(
                f"INSERT INTO {table} ({column}, parent_host_id) VALUES (?, ?)",  # nosec B608 - fixed names
                [(int(owner), p) for p in wanted],
            )
        await db.commit()
    finally:
        await db.close()


async def set_host_dependencies(host_id: int, parent_ids: Iterable[int]) -> None:
    """Replace the hosts ``host_id`` depends on (the API checks them first:
    existing hosts, no self-reference, no cycle)."""
    await _replace("host_dependencies", "host_id", host_id, parent_ids)


async def set_group_dependencies(group_id: int, parent_ids: Iterable[int]) -> None:
    """Replace the hosts every host of group ``group_id`` depends on."""
    await _replace("group_dependencies", "group_id", group_id, parent_ids)


async def get_effective_host_parents(
    host_overrides: Mapping[int, Iterable[int]] | None = None,
    group_overrides: Mapping[int, Iterable[int]] | None = None,
) -> dict[int, set[int]]:
    """Every host's manual parents as the classifier uses them: its own,
    else its group's (a host never depends on itself). Two queries.

    ``host_overrides`` / ``group_overrides``: parents to use instead of the
    stored ones for those hosts / groups (an edit the API checks for a
    cycle before saving it)."""
    host_overrides = {int(k): {int(p) for p in v} for k, v in (host_overrides or {}).items()}
    group_overrides = {int(k): {int(p) for p in v} for k, v in (group_overrides or {}).items()}
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT host_id, parent_host_id FROM host_dependencies")
        own: dict[int, set[int]] = {}
        for r in rows_to_list(await cursor.fetchall()):
            own.setdefault(int(r["host_id"]), set()).add(int(r["parent_host_id"]))
        cursor = await db.execute("SELECT group_id, parent_host_id FROM group_dependencies")
        by_group: dict[int, set[int]] = {}
        for r in rows_to_list(await cursor.fetchall()):
            by_group.setdefault(int(r["group_id"]), set()).add(int(r["parent_host_id"]))
        by_group.update(group_overrides)
        by_group = {g: p for g, p in by_group.items() if p}
        members: list[dict] = []
        if by_group:
            marks = ", ".join("?" for _ in by_group)
            cursor = await db.execute(
                f"SELECT id, group_id FROM hosts WHERE group_id IN ({marks})",  # nosec B608 - placeholders only
                tuple(by_group),
            )
            members = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    own.update(host_overrides)
    parents = {h: set(p) for h, p in own.items() if p}
    for row in members:
        host = int(row["id"])
        if host in parents:
            continue
        found = by_group.get(int(row["group_id"]), set()) - {host}
        if found:
            parents[host] = set(found)
    return parents


async def list_open_monitoring_alert_metrics() -> list[str]:
    """The distinct metrics of the open (unacknowledged) monitoring alerts,
    for the alert correlation (``netcontrol.neighbor_alerts``)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT DISTINCT metric FROM monitoring_alerts WHERE acknowledged = 0")
        return sorted(str(r["metric"]) for r in rows_to_list(await cursor.fetchall()) if r.get("metric"))
    finally:
        await db.close()


# ── API-collected entities behind a root cause ───────────────────────────────


async def set_topology_entities_behind(provider: str, org_ref: int, behind: Mapping[tuple[str, str], dict]) -> None:
    """Store what each entity of one source is behind (``behind``: by
    ``(entity_type, entity_id)``); every other entity of the source is
    behind nothing."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE topology_entity_state SET behind_json = '' WHERE provider = ? AND org_ref = ? AND behind_json <> ''",
            (str(provider), int(org_ref)),
        )
        if behind:
            await db.executemany(
                """UPDATE topology_entity_state SET behind_json = ?
                   WHERE provider = ? AND org_ref = ? AND entity_type = ? AND entity_id = ?""",
                [
                    (json.dumps(value, sort_keys=True), str(provider), int(org_ref), str(key[0]), str(key[1]))
                    for key, value in behind.items()
                ],
            )
        await db.commit()
    finally:
        await db.close()


def parse_behind(text: Any) -> dict:
    """A stored ``behind_json`` as a dict (``{}`` when empty or not readable)."""
    try:
        value = json.loads(text) if text else {}
    except TypeError, ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def list_topology_entity_behind(provider: str, org_ref: int) -> dict[tuple[str, str], dict]:
    """What each entity of one source is stored behind (only those behind
    something)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT entity_type, entity_id, behind_json FROM topology_entity_state
               WHERE provider = ? AND org_ref = ? AND behind_json <> ''""",
            (str(provider), int(org_ref)),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return {(str(r["entity_type"]), str(r["entity_id"])): parse_behind(r["behind_json"]) for r in rows}


async def count_topology_entities_behind_hosts() -> dict[int, int]:
    """How many down API-collected entities are behind each inventory host
    (``{host_id: count}``), for the host down alert's message."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT behind_json FROM topology_entity_state WHERE state = 'down' AND behind_json LIKE ?",
            ('%"hosts": [%',),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    counts: dict[int, int] = {}
    for row in rows:
        for host_id in parse_behind(row["behind_json"]).get("hosts") or []:
            if isinstance(host_id, int) and not isinstance(host_id, bool):
                counts[host_id] = counts.get(host_id, 0) + 1
    return counts
