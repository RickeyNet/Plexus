"""Syslog alert rules: storage only.

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface.

Table: migrations 0119, 0138 and 0207 (``syslog_alert_rules``). The rule logic
(the built-in rules, matching, validation, the in-memory cache and the
engine) lives in ``netcontrol.syslog_rules`` and ``netcontrol.trap_rules``;
the API in ``netcontrol.routes.syslog_rules``. A row with an empty
``builtin_key`` is a custom rule of its ``source``: ``syslog``, or ``trap``
(a custom SNMP trap rule, whose varbind conditions and instance are the
JSON ``trap_match``); a row with one only overrides ``enabled``,
``severity`` and the scope and channels of that built-in rule. Both carry a
scope (``host_id``, ``group_id``: None for any) and ``channel_ids`` (a
list; stored as JSON text). The custom rule writers take the
``source`` they work on, so a syslog route never reaches a trap rule and
the reverse. ``list_syslog_messages_since`` reads the stored syslog
messages (``trap_syslog_events``), or the stored traps, for the restart
restore and the activity analysis (``netcontrol.syslog_activity``);
``get_stored_trap_event`` one stored trap (the trap rule test);
``get_event_with_host`` one stored message or trap and
``list_event_rule_alerts`` the syslog, trap and security event alerts open
in a span (the alert of each event, ``netcontrol.event_alerts``).

Timestamps are UTC ``YYYY-MM-DD HH:MM:SS`` text.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

import routes.database as _dbcore
from routes.db.custom_fields import _now
from routes.db.device_model import _insert, _select, _update
from routes.db.inventory import group_ids_condition

__all__ = [
    "create_syslog_alert_rule",
    "delete_syslog_alert_rule",
    "get_event_with_host",
    "get_stored_trap_event",
    "get_syslog_alert_rule",
    "list_event_rule_alerts",
    "list_syslog_alert_rules",
    "list_syslog_messages_since",
    "set_syslog_builtin_override",
    "update_syslog_alert_rule",
]

_SELECT = "SELECT * FROM syslog_alert_rules"
# The columns a custom rule's create and update write.
_CUSTOM_FIELDS = (
    "name",
    "enabled",
    "match_type",
    "pattern",
    "clear_pattern",
    "severity",
    "threshold_count",
    "threshold_window_seconds",
    "auto_resolve_minutes",
    "trap_match",
    "host_id",
    "group_id",
    "channel_ids",
)
# What a built-in rule's override row sets besides ``enabled`` and ``severity``.
ROUTING_FIELDS = ("host_id", "group_id", "channel_ids")


def _trap_match(raw: object) -> dict:
    """The stored ``trap_match`` JSON as a dict ({} when empty or unreadable)."""
    try:
        value = json.loads(str(raw or "") or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _channel_ids(raw: object) -> list[str]:
    """The stored ``channel_ids`` JSON as a list of ids ([] when empty or unreadable)."""
    try:
        value = json.loads(str(raw or "") or "[]")
    except ValueError:
        return []
    return [str(c) for c in value if str(c).strip()] if isinstance(value, list) else []


def _id(raw: Any) -> int | None:
    return int(raw) if raw is not None else None


def _rule(row: dict) -> dict:
    return {
        "id": int(row["id"]),
        "name": row["name"] or "",
        "enabled": bool(row["enabled"]),
        "builtin_key": row["builtin_key"] or "",
        "match_type": row["match_type"] or "",
        "pattern": row["pattern"] or "",
        "clear_pattern": row["clear_pattern"] or "",
        "severity": row["severity"] or "warning",
        "threshold_count": int(row["threshold_count"] or 1),
        "threshold_window_seconds": int(row["threshold_window_seconds"] or 0),
        "auto_resolve_minutes": int(row["auto_resolve_minutes"] or 0),
        "source": row.get("source") or "syslog",
        "trap_match": _trap_match(row.get("trap_match")),
        "host_id": _id(row.get("host_id")),
        "group_id": _id(row.get("group_id")),
        "channel_ids": _channel_ids(row.get("channel_ids")),
        "created_by": row["created_by"] or "",
        "created_at": row["created_at"] or "",
        "updated_at": row["updated_at"] or "",
    }


def _written(values: dict) -> dict:
    out = {k: values[k] for k in _CUSTOM_FIELDS if k in values}
    if "enabled" in out:
        out["enabled"] = 1 if out["enabled"] else 0
    if "trap_match" in out:
        out["trap_match"] = json.dumps(out["trap_match"] or {}, sort_keys=True)
    if "channel_ids" in out:
        out["channel_ids"] = json.dumps([str(c) for c in out["channel_ids"] or []])
    out["updated_at"] = _now()
    return out


async def list_syslog_alert_rules() -> list[dict]:
    """Every row: the custom rules and the built-in overrides, by id."""
    return [_rule(r) for r in await _select(_SELECT + " ORDER BY id")]


async def get_syslog_alert_rule(rule_id: int) -> dict | None:
    rows = await _select(_SELECT + " WHERE id = ?", (int(rule_id),))
    return _rule(rows[0]) if rows else None


def _custom_of(row: dict | None, source: str) -> dict | None:
    """``row`` when it is a custom rule of ``source``, else None."""
    if row is None or row["builtin_key"] or row["source"] != source:
        return None
    return row


async def create_syslog_alert_rule(values: dict, user: str = "", *, source: str = "syslog") -> dict:
    """A new custom rule of ``source`` from validated ``values``
    (``_CUSTOM_FIELDS``)."""
    written = _written(values)
    written["builtin_key"] = ""
    written["source"] = source
    written["created_by"] = user or ""
    new_id = await _insert("syslog_alert_rules", written, ValueError("The rule could not be saved."))
    record = await get_syslog_alert_rule(new_id)
    if record is None:  # pragma: no cover - the row was just written
        raise RuntimeError("record vanished after write")
    return record


async def update_syslog_alert_rule(rule_id: int, values: dict, *, source: str = "syslog") -> dict | None:
    """Replace the writable fields of a custom rule. None when no custom
    rule of ``source`` has the id (a built-in override row is changed
    through ``set_syslog_builtin_override``)."""
    if _custom_of(await get_syslog_alert_rule(rule_id), source) is None:
        return None
    await _update("syslog_alert_rules", int(rule_id), _written(values), ValueError("The rule could not be saved."))
    return await get_syslog_alert_rule(rule_id)


async def delete_syslog_alert_rule(rule_id: int, *, source: str = "syslog") -> dict | None:
    """Delete a custom rule; returns the deleted row, None when no custom
    rule of ``source`` has the id."""
    existing = _custom_of(await get_syslog_alert_rule(rule_id), source)
    if existing is None:
        return None
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM syslog_alert_rules WHERE id = ?", (int(rule_id),))
        await db.commit()
    finally:
        await db.close()
    return existing


async def set_syslog_builtin_override(
    builtin_key: str,
    enabled: bool,
    severity: str,
    user: str = "",
    *,
    source: str = "syslog",
    routing: dict | None = None,
) -> dict:
    """Store the ``enabled`` / ``severity`` override of a built-in rule of
    ``source`` (one row per built-in, created on its first change), and
    ``routing``'s ``host_id``, ``group_id`` and ``channel_ids`` when given."""
    rows = await _select(_SELECT + " WHERE builtin_key = ?", (builtin_key,))
    values = {"enabled": 1 if enabled else 0, "severity": severity, "updated_at": _now()}
    if routing is not None:
        written = _written({k: routing[k] for k in ROUTING_FIELDS if k in routing})
        values.update({k: written[k] for k in ROUTING_FIELDS if k in written})
    if rows:
        await _update("syslog_alert_rules", int(rows[0]["id"]), values, ValueError("The rule could not be saved."))
        rule_id = int(rows[0]["id"])
    else:
        rule_id = await _insert(
            "syslog_alert_rules",
            {**values, "builtin_key": builtin_key, "name": builtin_key, "source": source, "created_by": user or ""},
            ValueError("The rule could not be saved."),
        )
    record = await get_syslog_alert_rule(rule_id)
    if record is None:  # pragma: no cover - the row was just written
        raise RuntimeError("record vanished after write")
    return record


async def list_syslog_messages_since(
    seconds: int,
    *,
    before_id: int | None = None,
    limit: int = 5000,
    hosts_only: bool = False,
    group_ids: Iterable[int] | None = None,
    transports: Iterable[str] | None = None,
    event_type: str = "syslog",
) -> list[dict]:
    """One page of the syslog messages in ``trap_syslog_events`` received
    within the last ``seconds``, newest first (by id): ``id``, ``host_id``,
    ``source_ip``, ``message``, ``received_at``, ``transport`` and the
    host's ``device_type`` and ``hostname`` (empty for an unknown source).
    ``before_id``: the next page after the row with that id. ``hosts_only``:
    only the messages of inventory hosts. ``group_ids`` keeps the messages of
    hosts in those inventory groups (object scope: a message from an unknown
    source is left out), as ``get_trap_syslog_events`` does. ``transports``
    keeps the messages that arrived over those transports (``udp``, ``tcp``,
    ``tls``; None: all). ``event_type`` ``trap``: the stored traps instead,
    each with its ``raw_data`` (the datagram's first bytes, hex) as well."""
    trap = event_type == "trap"
    clauses = ["e.event_type = ?", "e.received_at >= datetime('now', ?)"]
    params: list = ["trap" if trap else "syslog", f"-{int(seconds)} seconds"]
    if before_id is not None:
        clauses.append("e.id < ?")
        params.append(int(before_id))
    if hosts_only:
        clauses.append("e.host_id IS NOT NULL")
    if transports is not None:
        wanted = sorted({str(t) for t in transports})
        if not wanted:
            return []
        clauses.append(f"e.transport IN ({', '.join('?' for _ in wanted)})")
        params.extend(wanted)
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    if scope_sql:
        clauses.append(scope_sql)
        params.extend(scope_params)
    params.append(int(limit))
    raw = " e.raw_data," if trap else ""
    return await _select(
        f"""SELECT e.id, e.host_id, e.source_ip, e.message, e.received_at, e.transport,{raw}
                   COALESCE(h.device_type, '') AS device_type, COALESCE(h.hostname, '') AS hostname
            FROM trap_syslog_events e
            LEFT JOIN hosts h ON h.id = e.host_id
            WHERE {" AND ".join(clauses)}
            ORDER BY e.id DESC LIMIT ?""",  # nosec B608 - fixed clauses, placeholders only
        tuple(params),
    )


async def get_stored_trap_event(event_id: int) -> dict | None:
    """One stored trap of ``trap_syslog_events``: ``id``, ``host_id``,
    ``source_ip``, ``oid``, ``message``, ``raw_data``, ``received_at``;
    None when no trap has the id."""
    rows = await _select(
        "SELECT id, host_id, source_ip, oid, message, raw_data, received_at FROM trap_syslog_events "
        "WHERE id = ? AND event_type = 'trap'",
        (int(event_id),),
    )
    return rows[0] if rows else None


async def get_event_with_host(event_id: int) -> dict | None:
    """One stored syslog message or trap of ``trap_syslog_events`` (every
    column) with its inventory host's ``hostname`` and ``ip_address`` (None
    for an unknown source); None when no event has the id."""
    rows = await _select(
        """SELECT e.*, h.hostname, h.ip_address
           FROM trap_syslog_events e
           LEFT JOIN hosts h ON h.id = e.host_id
           WHERE e.id = ?""",
        (int(event_id),),
    )
    return rows[0] if rows else None


async def list_event_rule_alerts(
    alert_types: Iterable[str],
    since: str,
    until: str,
    *,
    host_ids: Iterable[int] | None = None,
    dedup_keys: Iterable[str] | None = None,
    limit: int = 2000,
) -> list[dict]:
    """The monitoring alerts of ``alert_types`` (``syslog`` and ``trap``
    rule alerts, ``security_event`` alerts) that were open at some time
    between ``since`` and ``until`` (stored timestamps,
    ``YYYY-MM-DD HH:MM:SS``): raised at or before ``until`` and last seen
    at or after ``since``; only those of ``host_ids`` and of ``dedup_keys``
    when given (an empty one: none). Each: ``id``, ``host_id``,
    ``alert_type``, ``metric``, ``dedup_key``, ``severity``,
    ``acknowledged``, ``created_at``, ``last_seen_at``, ``cleared_at``."""
    types = sorted({str(t) for t in alert_types})
    clauses = [f"alert_type IN ({', '.join('?' for _ in types)})", "created_at <= ?", "last_seen_at >= ?"]
    params: list = [*types, str(until), str(since)]
    for column, values in (("host_id", host_ids), ("dedup_key", dedup_keys)):
        if values is None:
            continue
        wanted = sorted({int(v) if column == "host_id" else str(v) for v in values})
        if not wanted:
            return []
        clauses.append(f"{column} IN ({', '.join('?' for _ in wanted)})")
        params.extend(wanted)
    if not types:
        return []
    params.append(int(limit))
    return await _select(
        f"""SELECT id, host_id, alert_type, metric, dedup_key, severity, acknowledged,
                   created_at, last_seen_at, cleared_at
            FROM monitoring_alerts
            WHERE {" AND ".join(clauses)}
            ORDER BY id DESC LIMIT ?""",  # nosec B608 - fixed clauses, placeholders only
        tuple(params),
    )
