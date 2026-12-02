"""Wireless controllers and access points: storage only (the reads and the
rules are ``netcontrol.wireless_health``, the API
``netcontrol.routes.wireless``).

Tables (migration 0162):

- ``wireless_controllers``: per inventory host asked for the controller
  tables, the result of its last read and its totals.
- ``wireless_aps``: one row per access point, keyed by ``scope_ref``
  (``host:<id>`` for a controller host, ``meraki:<source id>`` for a Meraki
  organization) and ``ap_key`` (the AP's MAC without separators over SNMP,
  its serial on Meraki).
- ``wireless_ap_samples``: clients and radios per AP and read, kept for the
  monitoring ``retention_days``.
- ``wireless_ap_transitions``: each state change, kept for the
  ``sla_retention_days``.

Times are ``TIMESTAMPTZ``; they are handed out as ISO 8601 UTC text.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.path_tests import utc_text

__all__ = [
    "apply_wireless_read",
    "delete_wireless_ap",
    "get_wireless_ap",
    "get_wireless_controller",
    "list_wireless_ap_samples",
    "list_wireless_ap_transitions",
    "list_wireless_aps",
    "list_wireless_controllers",
    "purge_wireless_data",
    "save_wireless_controller",
]

_AP_TIME_COLUMNS = ("first_seen", "last_seen", "state_since")
_CONTROLLER_TIME_COLUMNS = ("attempted_at", "read_at", "inventory_at")
# The columns a read writes on an AP row (besides the keys and times).
AP_COLUMNS = (
    "host_id",
    "org_ref",
    "source",
    "vendor",
    "name",
    "mac",
    "model",
    "serial",
    "location",
    "network",
    "controller_name",
    "state",
    "raw_status",
    "ever_up",
    "missing",
    "clients",
    "radios",
    "max_utilization",
    "util_streak",
    "alert_state",
    "joined_seconds",
)
_TEXT_COLUMNS = frozenset(
    {"source", "vendor", "name", "mac", "model", "serial", "location", "network", "controller_name", "raw_status"}
)
_CONTROLLER_COLUMNS = (
    "vendor",
    "result",
    "message",
    "attempted_at",
    "read_at",
    "inventory_at",
    "aps_total",
    "aps_joined",
    "clients",
)


def _loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _ap_row(row: dict) -> dict:
    for column in _AP_TIME_COLUMNS:
        if column in row:
            row[column] = utc_text(row[column])
    row["radios"] = _loads(row.get("radios"), [])
    row["alert_state"] = _loads(row.get("alert_state"), {})
    row["ever_up"] = bool(row.get("ever_up"))
    row["missing"] = bool(row.get("missing"))
    return row


def _controller_row(row: dict) -> dict:
    for column in _CONTROLLER_TIME_COLUMNS:
        if column in row:
            row[column] = utc_text(row[column])
    return row


# ── Controllers ──────────────────────────────────────────────────────────────


async def get_wireless_controller(host_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM wireless_controllers WHERE host_id = ?", (int(host_id),))
        row = await cursor.fetchone()
        return _controller_row(dict(row)) if row else None
    finally:
        await db.close()


async def list_wireless_controllers(*, controllers_only: bool = True) -> list[dict]:
    """The controller rows with their host's name, address and group;
    ``controllers_only``: the hosts whose last answer was a controller's."""
    where = "WHERE c.result = 'ok' OR c.aps_total > 0" if controllers_only else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT c.*, h.hostname, h.ip_address, h.group_id, h.device_type
                FROM wireless_controllers c JOIN hosts h ON h.id = c.host_id
                {where}
                ORDER BY LOWER(h.hostname), c.host_id"""  # nosec B608 - fixed text
        )
        return [_controller_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def save_wireless_controller(host_id: int, **fields: Any) -> None:
    """Insert or update a host's controller row with ``fields`` (columns of
    ``wireless_controllers``; others are ignored). A host that no longer
    exists is skipped."""
    values = {k: v for k, v in fields.items() if k in _CONTROLLER_COLUMNS}
    if not values:
        return
    columns = list(values)
    marks = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{c} = excluded.{c}" for c in columns)
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"""INSERT INTO wireless_controllers (host_id, {", ".join(columns)})
                SELECT h.id, {marks} FROM hosts h WHERE h.id = ?
                ON CONFLICT (host_id) DO UPDATE SET {updates}""",  # nosec B608 - fixed column names
            (*values.values(), int(host_id)),
        )
        await db.commit()
    finally:
        await db.close()


# ── Access points ────────────────────────────────────────────────────────────


async def list_wireless_aps(
    scope_ref: str | None = None,
    *,
    host_ids: Iterable[int] | None = None,
    org_refs: Iterable[int] | None = None,
) -> list[dict]:
    """APs, by name; ``scope_ref``: of one controller or organization;
    ``host_ids`` / ``org_refs``: only the controller APs of these hosts and
    the Meraki APs of these sources (either given alone limits that kind
    and drops the other)."""
    clauses: list[str] = []
    params: list[Any] = []
    if scope_ref:
        clauses.append("a.scope_ref = ?")
        params.append(scope_ref)
    if host_ids is not None or org_refs is not None:
        parts: list[str] = []
        hosts = sorted({int(h) for h in host_ids or ()})
        orgs = sorted({int(o) for o in org_refs or ()})
        if hosts:
            parts.append(f"a.host_id IN ({', '.join('?' for _ in hosts)})")
            params.extend(hosts)
        if orgs:
            parts.append(f"(a.host_id IS NULL AND a.org_ref IN ({', '.join('?' for _ in orgs)}))")
            params.extend(orgs)
        clauses.append("(" + " OR ".join(parts) + ")" if parts else "1 = 0")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT a.*, h.hostname AS controller_hostname, h.group_id AS group_id
                FROM wireless_aps a LEFT JOIN hosts h ON h.id = a.host_id
                {where}
                ORDER BY LOWER(a.name), a.id""",  # nosec B608 - fixed clauses, values bound
            tuple(params),
        )
        return [_ap_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_wireless_ap(ap_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT a.*, h.hostname AS controller_hostname, h.group_id AS group_id
               FROM wireless_aps a LEFT JOIN hosts h ON h.id = a.host_id WHERE a.id = ?""",
            (int(ap_id),),
        )
        row = await cursor.fetchone()
        return _ap_row(dict(row)) if row else None
    finally:
        await db.close()


async def delete_wireless_ap(ap_id: int) -> bool:
    """Forget one AP (its samples and transitions go with it)."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM wireless_aps WHERE id = ? RETURNING id", (int(ap_id),))
        gone = await cursor.fetchone() is not None
        await db.commit()
        return gone
    finally:
        await db.close()


def _ap_values(row: dict) -> tuple:
    values = []
    for column in AP_COLUMNS:
        value = row.get(column)
        if column in ("radios", "alert_state"):
            value = json.dumps(value if value is not None else ([] if column == "radios" else {}), sort_keys=True)
        elif column in ("ever_up", "missing"):
            value = 1 if value else 0
        elif column == "util_streak":
            value = int(value or 0)
        elif column in _TEXT_COLUMNS:
            value = str(value or "")
        values.append(value)
    return tuple(values)


async def apply_wireless_read(
    scope_ref: str,
    rows: Sequence[dict],
    deletes: Iterable[int],
    transitions: Sequence[tuple[str, str, str]],
    *,
    now: datetime,
    samples: Iterable[str] = (),
) -> dict[str, int]:
    """Store one read of a controller or organization in one transaction.

    ``rows``: the AP rows to write (``ap_key``, ``state_since`` when it
    changed, and ``AP_COLUMNS``; a row with an ``id`` is updated, one
    without is inserted). ``deletes``: AP ids to forget. ``transitions``:
    ``(ap_key, old_state, new_state)`` at ``now``. ``samples``: the
    ``ap_key`` of each AP whose clients and radios are stored as a sample
    at ``now``. Returns the counts written."""
    gone = sorted({int(i) for i in deletes})
    db = await _dbcore.get_db()
    try:
        if gone:
            await db.executemany("DELETE FROM wireless_aps WHERE id = ?", [(i,) for i in gone])
        updates = [r for r in rows if r.get("id")]
        inserts = [r for r in rows if not r.get("id")]
        if updates:
            sets = ", ".join(f"{c} = ?" for c in AP_COLUMNS)
            await db.executemany(
                f"UPDATE wireless_aps SET {sets}, last_seen = ?, state_since = ? WHERE id = ?",  # nosec B608 - fixed columns
                [
                    (*_ap_values(r), r.get("last_seen") or now, r.get("state_since") or now, int(r["id"]))
                    for r in updates
                ],
            )
        if inserts:
            columns = ("scope_ref", "ap_key", *AP_COLUMNS, "first_seen", "last_seen", "state_since")
            marks = ", ".join("?" for _ in columns)
            await db.executemany(
                f"""INSERT INTO wireless_aps ({", ".join(columns)}) VALUES ({marks})
                    ON CONFLICT (scope_ref, ap_key) DO NOTHING""",  # nosec B608 - fixed columns
                [(scope_ref, str(r["ap_key"]), *_ap_values(r), now, now, now) for r in inserts],
            )
        cursor = await db.execute("SELECT id, ap_key FROM wireless_aps WHERE scope_ref = ?", (scope_ref,))
        ids = {str(r["ap_key"]): int(r["id"]) for r in rows_to_list(await cursor.fetchall())}
        moves = [(ids[key], old, new, now) for key, old, new in transitions if key in ids]
        if moves:
            await db.executemany(
                "INSERT INTO wireless_ap_transitions (ap_id, old_state, new_state, changed_at) VALUES (?, ?, ?, ?)",
                moves,
            )
        by_key = {str(r["ap_key"]): r for r in rows}
        points = [
            (ids[key], now, by_key[key].get("clients"), json.dumps(by_key[key].get("radios") or [], sort_keys=True))
            for key in samples
            if key in ids and key in by_key
        ]
        if points:
            await db.executemany(
                "INSERT INTO wireless_ap_samples (ap_id, sampled_at, clients, radios) VALUES (?, ?, ?, ?)",
                points,
            )
        await db.commit()
    finally:
        await db.close()
    return {"written": len(rows), "deleted": len(gone), "transitions": len(moves), "samples": len(points)}


async def list_wireless_ap_samples(ap_id: int, since: datetime, *, limit: int = 5000) -> list[dict]:
    """An AP's samples since ``since``, oldest first (the newest ``limit``)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT sampled_at, clients, radios FROM (
                   SELECT sampled_at, clients, radios FROM wireless_ap_samples
                   WHERE ap_id = ? AND sampled_at >= ?
                   ORDER BY sampled_at DESC LIMIT ?
               ) recent ORDER BY sampled_at""",
            (int(ap_id), since, int(limit)),
        )
        return [
            {"sampled_at": utc_text(r["sampled_at"]), "clients": r["clients"], "radios": _loads(r["radios"], [])}
            for r in rows_to_list(await cursor.fetchall())
        ]
    finally:
        await db.close()


async def list_wireless_ap_transitions(ap_ids: Iterable[int], since: datetime) -> dict[int, dict[str, Any]]:
    """Per AP: the state it was in at ``since`` (its last change before,
    ``unknown`` when none) and its changes since, oldest first:
    ``{ap_id: {"initial": state, "changes": [(changed_at, new_state)]}}``.
    Times are ``YYYY-MM-DD HH:MM:SS`` UTC text."""
    ids = sorted({int(i) for i in ap_ids})
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    out: dict[int, dict[str, Any]] = {i: {"initial": "unknown", "changes": []} for i in ids}
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT DISTINCT ON (ap_id) ap_id, new_state FROM wireless_ap_transitions
                WHERE ap_id IN ({marks}) AND changed_at < ?
                ORDER BY ap_id, changed_at DESC, id DESC""",  # nosec B608 - placeholders only
            (*ids, since),
        )
        for r in rows_to_list(await cursor.fetchall()):
            out[int(r["ap_id"])]["initial"] = str(r["new_state"])
        cursor = await db.execute(
            f"""SELECT ap_id, new_state, changed_at FROM wireless_ap_transitions
                WHERE ap_id IN ({marks}) AND changed_at >= ?
                ORDER BY changed_at, id""",  # nosec B608 - placeholders only
            (*ids, since),
        )
        for r in rows_to_list(await cursor.fetchall()):
            stamp = utc_text(r["changed_at"]) or ""
            out[int(r["ap_id"])]["changes"].append((stamp.replace("T", " ").rstrip("Z"), str(r["new_state"])))
    finally:
        await db.close()
    return out


async def purge_wireless_data(retention_days: int, sla_retention_days: int) -> int:
    """Delete samples older than ``retention_days``, transitions older than
    ``sla_retention_days`` and the APs no read has listed for
    ``retention_days`` (a controller removed, a Meraki organization
    deleted). Returns the rows deleted."""
    now = datetime.now(UTC)
    raw_cutoff = now - timedelta(days=max(1, int(retention_days)))
    sla_cutoff = now - timedelta(days=max(1, int(sla_retention_days)))
    deleted = await _dbcore.chunked_delete("wireless_ap_samples", "sampled_at < ?", (raw_cutoff,))
    deleted += await _dbcore.chunked_delete("wireless_ap_transitions", "changed_at < ?", (sla_cutoff,))
    deleted += await _dbcore.chunked_delete("wireless_aps", "last_seen < ?", (raw_cutoff,))
    return deleted
