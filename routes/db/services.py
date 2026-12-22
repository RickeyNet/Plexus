"""Services: storage only (the status rule is ``netcontrol.service_status``;
the evaluation, alerts and API are ``netcontrol.routes.services``).

Tables (migration 0155): ``services`` (settings, status, the alert level
already sent, the stored SLA result), ``service_members`` (hosts,
interfaces and probes, with the state the last evaluation found; a member
goes with its host or probe) and ``service_status_history`` (status
periods, the open one with ``ended_at`` NULL; kept for
``sla_retention_days``). Times are ``TIMESTAMPTZ``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.scalars import fetch_required_scalar

__all__ = [
    "SERVICE_SLA_COLUMNS",
    "apply_service_evaluation",
    "count_monitored_states",
    "count_services",
    "create_service",
    "delete_service",
    "get_service",
    "get_service_history",
    "get_service_member_inputs",
    "get_service_periods",
    "list_services",
    "purge_service_history",
    "record_service_sla",
    "service_name_taken",
    "update_service",
]

SERVICE_SLA_COLUMNS = (
    "uptime_target_pct",
    "uptime_warning_pct",
    "latency_target_ms",
    "latency_warning_ms",
    "window_days",
)

_MEMBER_SELECT = """SELECT m.id, m.service_id, m.member_type, m.host_id, h.hostname AS hostname,
                           h.group_id AS host_group_id, m.if_name, m.probe_id, p.name AS probe_name,
                           p.host_id AS probe_host_id, m.group_name, m.state, m.detail
                    FROM service_members m
                    LEFT JOIN hosts h ON h.id = m.host_id
                    LEFT JOIN synthetic_probes p ON p.id = m.probe_id"""


def _service(row: dict) -> dict:
    item = dict(row)
    item["enabled"] = bool(item.get("enabled"))
    item["sla"] = {c: item.pop(c, None) for c in SERVICE_SLA_COLUMNS}
    try:
        item["sla_status"] = json.loads(item.pop("sla_status_json", None) or "{}")
    except TypeError, ValueError:
        item["sla_status"] = {}
    item["members"] = []
    return item


async def _attach_members(db, services: list[dict]) -> list[dict]:
    if not services:
        return services
    by_id = {int(s["id"]): s for s in services}
    marks = ", ".join("?" for _ in by_id)
    cursor = await db.execute(
        f"{_MEMBER_SELECT} WHERE m.service_id IN ({marks}) ORDER BY m.service_id, m.id",  # nosec B608
        tuple(by_id),
    )
    for row in rows_to_list(await cursor.fetchall()):
        by_id[int(row["service_id"])]["members"].append(row)
    return services


async def list_services(*, enabled_only: bool = False) -> list[dict]:
    """Every service with its members (and their hosts' and probes' names
    and inventory groups), by name. Two queries."""
    where = " WHERE enabled = 1" if enabled_only else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"SELECT * FROM services{where} ORDER BY LOWER(name), id")  # nosec B608
        services = [_service(r) for r in rows_to_list(await cursor.fetchall())]
        return await _attach_members(db, services)
    finally:
        await db.close()


async def get_service(service_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM services WHERE id = ?", (int(service_id),))
        row = row_to_dict(await cursor.fetchone())
        if row is None:
            return None
        return (await _attach_members(db, [_service(row)]))[0]
    finally:
        await db.close()


async def count_services() -> int:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT COUNT(*) AS n FROM services")
        row = await cursor.fetchone()
        return int(row["n"] or 0) if row else 0
    finally:
        await db.close()


# The service monitoring tables ``count_monitored_states`` reads: each has
# ``id``, ``enabled`` and ``status`` (and probes and path tests ``host_id``).
_STATE_TABLES = frozenset({"services", "synthetic_probes", "path_tests"})


async def count_monitored_states(
    table: str, *, ids: Iterable[int] | None = None, condition: str = "", params: Iterable[Any] = ()
) -> dict[str, Any]:
    """How many services, synthetic probes or path tests (``table``) there
    are: ``total``, ``disabled``, and ``by_status`` (status -> count of the
    enabled ones). ``ids`` keeps only those row ids; ``condition`` (``?``
    placeholders, ``params``) is a SQL condition on the table's columns,
    such as the caller's object scope (``netcontrol.object_scope.sql_condition``)."""
    if table not in _STATE_TABLES:
        raise ValueError(f"not a service monitoring table: {table!r}")
    where = ["1 = 1"]
    args: list[Any] = []
    if condition:
        where.append(condition)
        args.extend(params)
    if ids is not None:
        id_list = sorted({int(i) for i in ids})
        if not id_list:
            return {"total": 0, "disabled": 0, "by_status": {}}
        where.append(f"id IN ({','.join('?' * len(id_list))})")
        args.extend(id_list)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT enabled, status, COUNT(*) AS n FROM {table} WHERE {' AND '.join(where)} "  # noqa: S608  # nosec B608 - table from _STATE_TABLES, values as placeholders
            "GROUP BY enabled, status",
            tuple(args),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    out: dict[str, Any] = {"total": 0, "disabled": 0, "by_status": {}}
    for row in rows:
        n = int(row["n"] or 0)
        out["total"] += n
        if row["enabled"]:
            status = str(row["status"] or "unknown")
            out["by_status"][status] = out["by_status"].get(status, 0) + n
        else:
            out["disabled"] += n
    return out


async def service_name_taken(name: str, exclude_id: int | None = None) -> bool:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT id FROM services WHERE LOWER(name) = LOWER(?) AND id <> ?", (name, int(exclude_id or 0))
        )
        return await cursor.fetchone() is not None
    finally:
        await db.close()


async def _replace_members(db, service_id: int, members: list[dict]) -> None:
    await db.execute("DELETE FROM service_members WHERE service_id = ?", (int(service_id),))
    if members:
        await db.executemany(
            """INSERT INTO service_members (service_id, member_type, host_id, if_name, probe_id, group_name)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [
                (
                    int(service_id),
                    m["member_type"],
                    m.get("host_id"),
                    m.get("if_name") or "",
                    m.get("probe_id"),
                    m.get("group_name") or "",
                )
                for m in members
            ],
        )


async def create_service(fields: dict, created_by: str = "") -> int:
    """Store a new service with its members; its status starts
    ``unknown`` with an open ``unknown`` period. Returns its id."""
    sla = fields.get("sla") or {}
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""INSERT INTO services (name, description, enabled, {", ".join(SERVICE_SLA_COLUMNS)},
                                      status, status_since, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'unknown', NOW(), ?) RETURNING id""",  # nosec B608 - fixed columns
            (
                fields["name"],
                fields.get("description") or "",
                1 if fields.get("enabled", True) else 0,
                *(sla.get(c) for c in SERVICE_SLA_COLUMNS),
                created_by,
            ),
        )
        service_id = int(await fetch_required_scalar(cursor, "service insert"))
        await _replace_members(db, service_id, list(fields.get("members") or []))
        await db.execute(
            "INSERT INTO service_status_history (service_id, status, started_at) VALUES (?, 'unknown', NOW())",
            (service_id,),
        )
        await db.commit()
        return service_id
    finally:
        await db.close()


async def update_service(service_id: int, fields: dict) -> None:
    """Write the given writable fields (``members`` replaces every member).
    A changed SLA clears the stored SLA result (it is evaluated again)."""
    sets: list[str] = []
    values: list[Any] = []
    for column in ("name", "description"):
        if column in fields:
            sets.append(f"{column} = ?")
            values.append(fields[column])
    if "enabled" in fields:
        sets.append("enabled = ?")
        values.append(1 if fields["enabled"] else 0)
    if "sla" in fields:
        for column in SERVICE_SLA_COLUMNS:
            sets.append(f"{column} = ?")
            values.append(fields["sla"].get(column))
        sets.append("sla_status_json = '{}'")
        sets.append("sla_evaluated_at = NULL")
    sets.append("updated_at = NOW()")
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"UPDATE services SET {', '.join(sets)} WHERE id = ?",  # nosec B608 - fixed column names
            (*values, int(service_id)),
        )
        if "members" in fields:
            await _replace_members(db, service_id, list(fields["members"] or []))
        await db.commit()
    finally:
        await db.close()


async def delete_service(service_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM services WHERE id = ?", (int(service_id),))
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()


async def get_service_member_inputs(host_ids: Iterable[int], interface_host_ids: Iterable[int]) -> dict[str, Any]:
    """What member states are computed from, in three queries whatever the
    number of members: ``host_states`` (host id -> the new state of its
    newest host availability transition; a host not polled
    (``unknown``, ``netcontrol.poll_staleness``) whose last known state was
    ``down`` stays ``down``, as ``get_down_host_states`` has it), ``interfaces`` (host id -> the
    ``if_details`` of its newest poll that stored them, for
    ``interface_host_ids``) and ``probes`` (probe id -> its ``status``,
    ``enabled``, ``last_detail`` and ``name``)."""
    hosts = sorted({int(h) for h in host_ids})
    iface_hosts = sorted({int(h) for h in interface_host_ids})
    out: dict[str, Any] = {"host_states": {}, "interfaces": {}, "probes": {}}
    db = await _dbcore.get_db(read_only=True)
    try:
        if hosts:
            marks = ", ".join("?" for _ in hosts)
            cursor = await db.execute(
                f"""SELECT h.id AS host_id,
                           CASE WHEN t.new_state = 'unknown' AND k.new_state = 'down'
                                THEN 'down' ELSE t.new_state END AS new_state
                    FROM hosts h
                    JOIN LATERAL (
                        SELECT a.new_state FROM availability_transitions a
                        WHERE a.host_id = h.id AND a.entity_type = 'host' AND a.entity_id = ''
                        ORDER BY a.id DESC LIMIT 1
                    ) t ON TRUE
                    LEFT JOIN LATERAL (
                        SELECT a.new_state FROM availability_transitions a
                        WHERE a.host_id = h.id AND a.entity_type = 'host' AND a.entity_id = ''
                          AND a.new_state <> 'unknown'
                        ORDER BY a.id DESC LIMIT 1
                    ) k ON TRUE
                    WHERE h.id IN ({marks})""",  # nosec B608 - placeholders only
                tuple(hosts),
            )
            out["host_states"] = {int(r["host_id"]): str(r["new_state"]) for r in rows_to_list(await cursor.fetchall())}
        if iface_hosts:
            marks = ", ".join("?" for _ in iface_hosts)
            cursor = await db.execute(
                f"""SELECT h.id AS host_id, p.if_details
                    FROM hosts h
                    JOIN LATERAL (
                        SELECT mp.if_details FROM monitoring_polls mp
                        WHERE mp.host_id = h.id AND mp.if_details IS NOT NULL AND mp.if_details <> '[]'
                        ORDER BY mp.polled_at DESC, mp.id DESC LIMIT 1
                    ) p ON TRUE
                    WHERE h.id IN ({marks})""",  # nosec B608 - placeholders only
                tuple(iface_hosts),
            )
            for row in rows_to_list(await cursor.fetchall()):
                try:
                    details = json.loads(row["if_details"] or "[]")
                except TypeError, ValueError:
                    details = []
                out["interfaces"][int(row["host_id"])] = details if isinstance(details, list) else []
        cursor = await db.execute(
            """SELECT p.id, p.name, p.status, p.enabled, p.last_detail FROM synthetic_probes p
               WHERE p.id IN (SELECT DISTINCT probe_id FROM service_members WHERE probe_id IS NOT NULL)"""
        )
        out["probes"] = {int(r["id"]): r for r in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()
    return out


async def apply_service_evaluation(
    service_id: int,
    status: str,
    members: list[tuple[int, str, str]],
    now: datetime,
    *,
    alert_level: int | None = None,
) -> bool:
    """Store one evaluation of a service in one transaction: the member
    states that changed (``(member id, state, detail)``), and, when the
    status changed, the new status, the end of the open period and a new
    one. ``alert_level``: the alert level now sent. Returns whether the
    status changed."""
    db = await _dbcore.get_db()
    try:
        # One statement decides whether the status changed, so two
        # evaluations of the same service at once open one period.
        cursor = await db.execute(
            "UPDATE services SET status = ?, status_since = ? WHERE id = ? AND status <> ? RETURNING id",
            (status, now, int(service_id), status),
        )
        changed = bool(await cursor.fetchall())
        if members:
            await db.executemany(
                "UPDATE service_members SET state = ?, detail = ? WHERE id = ? AND (state <> ? OR detail <> ?)",
                [(state, detail, int(member_id), state, detail) for member_id, state, detail in members],
            )
        if changed:
            await db.execute(
                "UPDATE service_status_history SET ended_at = ? WHERE service_id = ? AND ended_at IS NULL",
                (now, int(service_id)),
            )
            await db.execute(
                "INSERT INTO service_status_history (service_id, status, started_at) VALUES (?, ?, ?)",
                (int(service_id), status, now),
            )
        if alert_level is not None:
            await db.execute("UPDATE services SET alert_level = ? WHERE id = ?", (int(alert_level), int(service_id)))
        await db.commit()
        return changed
    finally:
        await db.close()


async def record_service_sla(service_id: int, sla_status: dict, evaluated_at: datetime) -> None:
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE services SET sla_status_json = ?, sla_evaluated_at = ? WHERE id = ?",
            (json.dumps(sla_status, sort_keys=True), evaluated_at, int(service_id)),
        )
        await db.commit()
    finally:
        await db.close()


async def get_service_periods(service_ids: Iterable[int], window_start: datetime) -> dict[int, list[dict]]:
    """Per service: its status periods that overlap ``[window_start, now]``
    (time order), in one query."""
    ids = sorted({int(i) for i in service_ids})
    out: dict[int, list[dict]] = {i: [] for i in ids}
    if not ids:
        return out
    marks = ", ".join("?" for _ in ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT service_id, status, started_at, ended_at FROM service_status_history
                WHERE service_id IN ({marks}) AND (ended_at IS NULL OR ended_at > ?)
                ORDER BY service_id, started_at, id""",  # nosec B608 - placeholders only
            (*ids, window_start),
        )
        for row in rows_to_list(await cursor.fetchall()):
            out[int(row["service_id"])].append(row)
    finally:
        await db.close()
    return out


async def get_service_history(service_id: int, limit: int = 200) -> list[dict]:
    """The status periods of one service, newest first."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT status, started_at, ended_at FROM service_status_history
               WHERE service_id = ? ORDER BY started_at DESC, id DESC LIMIT ?""",
            (int(service_id), max(1, int(limit))),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def purge_service_history(retention_days: int) -> int:
    """Delete the status periods that ended more than ``retention_days``
    ago (open periods are kept)."""
    cutoff = datetime.now(UTC) - timedelta(days=max(1, int(retention_days)))
    return await _dbcore.chunked_delete("service_status_history", "ended_at < ?", (cutoff,))
