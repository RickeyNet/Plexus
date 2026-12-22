"""Endpoint tracking: storage only (the API, the schedule and the alerts are
``netcontrol.routes.endpoint_tracking``, the rules ``netcontrol.endpoint_tracking``).

Tables (migration 0221):

- ``mac_known_addresses``: every MAC address ever seen, per place (``h:<host
  id>`` a switch, ``m:<org_ref>:<network_id>`` a Meraki network) and VLAN.
  Never aged: "never seen before" must outlive the MAC history. A new row is
  ``pending`` until a pass has judged it, except those of a place's first
  read, which is its starting point.
- ``mac_watches``: the watched addresses, each with where it was last seen.
- ``mac_new_rules``: where an address never seen before raises an alert.
- ``switch_port_use``: per switch port, when it was first read and when it
  last had a link or an address.

Times are ``TIMESTAMPTZ``; the watches and rules hand them out as ISO 8601
UTC text.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.inventory import group_ids_condition
from routes.db.monitoring import _resolve_alerts_where
from routes.db.path_tests import utc_text
from routes.db.scalars import fetch_scalar

__all__ = [
    "clear_pending_addresses",
    "count_mac_new_rules",
    "count_mac_watches",
    "create_mac_new_rule",
    "create_mac_watch",
    "delete_mac_new_rule",
    "delete_mac_watch",
    "get_known_addresses",
    "get_mac_locations",
    "get_mac_new_rule",
    "get_mac_watch",
    "get_switch_port_inventory",
    "get_switch_port_use",
    "list_mac_new_rules",
    "list_mac_watches",
    "list_pending_addresses",
    "list_switch_links",
    "list_switches_with_macs",
    "mac_new_rule_name_taken",
    "record_port_use",
    "resolve_endpoint_alerts",
    "update_mac_new_rule",
    "update_mac_watch",
]

# Values per query (bound parameters stay few).
_BATCH = 500

_WATCH_COLUMNS = (
    "name",
    "alert_appears",
    "alert_moves",
    "absent_hours",
    "severity",
    "location_key",
    "location_text",
    "location_uplink",
    "host_id",
    "vlan",
    "ip_address",
    "last_seen_at",
    "missing_since",
)
_RULE_COLUMNS = ("name", "enabled", "scope", "scope_ids", "vlans", "skip_randomized", "severity", "learn_until")


def _marks(values: Sequence[Any]) -> str:
    return ", ".join("?" * len(values))


def _batches(values: Iterable[Any]) -> Iterable[list[Any]]:
    items = sorted(set(values))
    for start in range(0, len(items), _BATCH):
        yield items[start : start + _BATCH]


def _stored(value: Any) -> Any:
    """A column's value as stored: a boolean as 0 / 1, a list as JSON."""
    if isinstance(value, bool):
        return int(value)
    return json.dumps(value) if isinstance(value, list) else value


def _columns(fields: dict, columns: Sequence[str]) -> dict[str, Any]:
    return {column: _stored(fields[column]) for column in columns if column in fields}


async def _write(sql: str, params: tuple) -> None:
    db = await _dbcore.get_db()
    try:
        await db.execute(sql, params)
        await db.commit()
    finally:
        await db.close()


async def _read(sql: str, params: tuple = ()) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def _insert(table: str, values: dict[str, Any]) -> int | None:
    """Insert a row; its id, ``None`` when a unique key is taken."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"INSERT INTO {table} ({', '.join(values)}) VALUES ({_marks(list(values))})"  # nosec B608 - fixed names
            " ON CONFLICT DO NOTHING RETURNING id",
            tuple(values.values()),
        )
        row = row_to_dict(await cursor.fetchone())
        await db.commit()
        return int(row["id"]) if row else None
    finally:
        await db.close()


async def _update(table: str, row_id: int, values: dict[str, Any]) -> None:
    if values:
        await _write(
            f"UPDATE {table} SET {', '.join(f'{c} = ?' for c in values)} WHERE id = ?",  # nosec B608 - fixed names
            (*values.values(), int(row_id)),
        )


async def _count(table: str) -> int:
    db = await _dbcore.get_db(read_only=True)
    try:
        return int(await fetch_scalar(await db.execute(f"SELECT COUNT(*) FROM {table}"), 0))  # nosec B608 - fixed names
    finally:
        await db.close()


# ── Every address ever seen ──────────────────────────────────────────────────


async def note_known_addresses(db: Any, place: str, host_id: int | None, sightings: Iterable[tuple[str, int]]) -> None:
    """Remember the (MAC, VLAN) pairs a read of ``place`` found, in the
    caller's transaction. Those not known there yet are ``pending``, unless
    nothing was known there at all: a first read is a starting point."""
    cursor = await db.execute("SELECT mac_address, vlan FROM mac_known_addresses WHERE place = ?", (place,))
    known = {(row["mac_address"], int(row["vlan"])) for row in rows_to_list(await cursor.fetchall())}
    fresh = {(str(mac).lower(), int(vlan or 0)) for mac, vlan in sightings if mac} - known
    if fresh:
        await db.executemany(
            """INSERT INTO mac_known_addresses (mac_address, place, vlan, host_id, pending)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
            [(mac, place, vlan, host_id, int(bool(known))) for mac, vlan in sorted(fresh)],
        )


async def list_pending_addresses() -> list[dict]:
    """The sightings no pass has judged yet, oldest first, each with its
    switch's name and group."""
    return await _read(
        """SELECT k.id, k.mac_address, k.place, k.vlan, k.host_id, h.hostname, h.group_id
           FROM mac_known_addresses k LEFT JOIN hosts h ON h.id = k.host_id
           WHERE k.pending = 1 ORDER BY k.id"""
    )


async def get_known_addresses(macs: Iterable[str]) -> list[dict]:
    """The judged sightings of these addresses."""
    rows: list[dict] = []
    for batch in _batches(macs):
        rows += await _read(
            f"""SELECT k.mac_address, k.vlan, k.host_id, h.group_id
                FROM mac_known_addresses k LEFT JOIN hosts h ON h.id = k.host_id
                WHERE k.pending = 0 AND k.mac_address IN ({_marks(batch)})""",  # nosec B608 - placeholders only
            tuple(batch),
        )
    return rows


async def clear_pending_addresses(ids: Iterable[int]) -> None:
    """These sightings have been judged."""
    for batch in _batches(ids):
        await _write(
            f"UPDATE mac_known_addresses SET pending = 0 WHERE id IN ({_marks(batch)})",  # nosec B608 - placeholders only
            tuple(batch),
        )


# ── Where an address is now ──────────────────────────────────────────────────


async def get_mac_locations(macs: Iterable[str]) -> tuple[list[dict], list[dict]]:
    """Where the newest reads have these addresses: the MAC table rows that
    the newest read of their switch wrote (one read writes one time;
    ``port_macs``: the addresses that read had on the port) and the Meraki
    clients (``newest``: the last activity of any client of their
    organization)."""
    hosts: list[dict] = []
    meraki: list[dict] = []
    for batch in _batches(macs):
        marks = _marks(batch)
        hosts += await _read(
            f"""SELECT m.host_id, m.mac_address, m.vlan, m.port_name, m.ip_address, m.last_seen,
                       h.hostname, h.group_id,
                       (SELECT COUNT(DISTINCT p.mac_address) FROM mac_address_table p
                        WHERE p.host_id = m.host_id AND p.port_name = m.port_name
                          AND p.last_seen = m.last_seen) AS port_macs
                FROM mac_address_table m JOIN hosts h ON h.id = m.host_id
                WHERE m.mac_address IN ({marks})
                  AND m.last_seen = (SELECT MAX(n.last_seen) FROM mac_address_table n
                                     WHERE n.host_id = m.host_id)""",  # nosec B608 - placeholders only
            tuple(batch),
        )
        meraki += await _read(
            f"""SELECT c.*, (SELECT MAX(n.last_seen) FROM meraki_clients n WHERE n.org_ref = c.org_ref) AS newest
                FROM meraki_clients c WHERE c.mac_address IN ({marks})""",  # nosec B608 - placeholders only
            tuple(batch),
        )
    return hosts, meraki


async def list_switch_links() -> list[dict]:
    """The discovered links between two devices whose MAC tables are read."""
    return await _read(
        """SELECT source_host_id, source_interface, target_host_id, target_interface FROM topology_links
           WHERE target_host_id IN (SELECT host_id FROM mac_address_table)
             AND source_host_id IN (SELECT host_id FROM mac_address_table)"""
    )


# ── The watch list ───────────────────────────────────────────────────────────


def _watch_row(row: dict) -> dict:
    for column in ("last_seen_at", "missing_since", "created_at"):
        row[column] = utc_text(row.get(column))
    for column in ("alert_appears", "alert_moves", "location_uplink"):
        row[column] = bool(row.get(column))
    return row


async def list_mac_watches() -> list[dict]:
    """Every watched address, sorted by name."""
    return [_watch_row(row) for row in await _read("SELECT * FROM mac_watches ORDER BY LOWER(name), id")]


async def get_mac_watch(watch_id: int) -> dict | None:
    rows = await _read("SELECT * FROM mac_watches WHERE id = ?", (int(watch_id),))
    return _watch_row(rows[0]) if rows else None


async def count_mac_watches() -> int:
    return await _count("mac_watches")


async def create_mac_watch(mac_address: str, fields: dict, created_by: str = "") -> int | None:
    """Insert a watch; its id, ``None`` when the address is watched already."""
    return await _insert(
        "mac_watches", {"mac_address": mac_address, **_columns(fields, _WATCH_COLUMNS), "created_by": created_by}
    )


async def update_mac_watch(watch_id: int, fields: dict) -> None:
    """Write the given settings, or the state a pass found."""
    await _update("mac_watches", watch_id, _columns(fields, _WATCH_COLUMNS))


async def delete_mac_watch(watch_id: int) -> None:
    await _write("DELETE FROM mac_watches WHERE id = ?", (int(watch_id),))


# ── New-address rules ────────────────────────────────────────────────────────


def _rule_row(row: dict) -> dict:
    for column in ("learn_until", "created_at"):
        row[column] = utc_text(row.get(column))
    for column in ("enabled", "skip_randomized"):
        row[column] = bool(row.get(column))
    for column in ("scope_ids", "vlans"):
        row[column] = json.loads(row.get(column) or "[]")
    return row


async def list_mac_new_rules() -> list[dict]:
    """Every new-address rule, sorted by name."""
    return [_rule_row(row) for row in await _read("SELECT * FROM mac_new_rules ORDER BY LOWER(name), id")]


async def get_mac_new_rule(rule_id: int) -> dict | None:
    rows = await _read("SELECT * FROM mac_new_rules WHERE id = ?", (int(rule_id),))
    return _rule_row(rows[0]) if rows else None


async def count_mac_new_rules() -> int:
    return await _count("mac_new_rules")


async def mac_new_rule_name_taken(name: str, exclude_id: int) -> bool:
    """Whether another rule has ``name`` (ignoring case)."""
    return bool(
        await _read(
            "SELECT id FROM mac_new_rules WHERE LOWER(name) = LOWER(?) AND id <> ? LIMIT 1", (name, int(exclude_id))
        )
    )


async def create_mac_new_rule(fields: dict, created_by: str = "") -> int | None:
    """Insert a rule; its id, ``None`` when its name is taken."""
    return await _insert("mac_new_rules", {**_columns(fields, _RULE_COLUMNS), "created_by": created_by})


async def update_mac_new_rule(rule_id: int, fields: dict) -> None:
    await _update("mac_new_rules", rule_id, _columns(fields, _RULE_COLUMNS))


async def delete_mac_new_rule(rule_id: int) -> None:
    await _write("DELETE FROM mac_new_rules WHERE id = ?", (int(rule_id),))


async def resolve_endpoint_alerts(key_prefix: str, resolved_by: str) -> int:
    """Resolve the alerts whose dedup key starts with ``key_prefix``: their
    watch or rule was removed or no longer asks for them (not a recovery: no
    notice). Returns how many were open."""
    where = "subject_kind = 'endpoint' AND starts_with(dedup_key, ?)"
    return len(await _resolve_alerts_where(where, (key_prefix,), resolved_by))


# ── Switch ports ─────────────────────────────────────────────────────────────


async def record_port_use(host_id: int, ports: dict[str, bool]) -> None:
    """Remember that these ports (by port key) were read, and of those with
    a link or an address (True) that they are in use now."""
    if not ports:
        return
    now = datetime.now(UTC)
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            """INSERT INTO switch_port_use (host_id, port_key, first_read_at, last_used_at) VALUES (?, ?, ?, ?)
               ON CONFLICT (host_id, port_key) DO UPDATE
               SET last_used_at = COALESCE(excluded.last_used_at, switch_port_use.last_used_at)""",
            [(int(host_id), key, now, now if used else None) for key, used in sorted(ports.items())],
        )
        await db.commit()
    finally:
        await db.close()


async def list_switches_with_macs(
    group_id: int | None = None, host_id: int | None = None, group_ids: Iterable[int] | None = None
) -> list[dict]:
    """The inventory hosts that reported a MAC table, by name; ``group_ids``:
    of those inventory groups only."""
    scope_sql, params = group_ids_condition("h.group_id", group_ids)
    clauses = ["EXISTS (SELECT 1 FROM mac_address_table m WHERE m.host_id = h.id)"]
    if scope_sql:
        clauses.append(scope_sql)
    for column, value in (("h.group_id", group_id), ("h.id", host_id)):
        if value is not None:
            clauses.append(f"{column} = ?")
            params = (*params, int(value))
    return await _read(
        f"""SELECT h.id AS host_id, h.hostname, h.ip_address, h.group_id, g.name AS group_name
            FROM hosts h LEFT JOIN inventory_groups g ON g.id = h.group_id
            WHERE {" AND ".join(clauses)} ORDER BY LOWER(h.hostname), h.id""",  # nosec B608 - fixed clauses, placeholders only
        params,
    )


async def _rows_by_host(table: str, host_ids: Iterable[int]) -> dict[int, list[dict]]:
    found: dict[int, list[dict]] = {}
    for batch in _batches(host_ids):
        for row in await _read(
            f"SELECT * FROM {table} WHERE host_id IN ({_marks(batch)})",  # nosec B608 - fixed names, placeholders only
            tuple(batch),
        ):
            found.setdefault(int(row["host_id"]), []).append(row)
    return found


async def get_switch_port_inventory(host_ids: Iterable[int]) -> dict[int, list[dict]]:
    """The ``interface_inventory`` rows of these hosts, by host."""
    return await _rows_by_host("interface_inventory", host_ids)


async def get_switch_port_use(host_ids: Iterable[int]) -> dict[int, dict[str, dict]]:
    """The ``switch_port_use`` rows of these hosts, by host and port key."""
    rows = await _rows_by_host("switch_port_use", host_ids)
    return {host_id: {str(row["port_key"]): row for row in found} for host_id, found in rows.items()}
