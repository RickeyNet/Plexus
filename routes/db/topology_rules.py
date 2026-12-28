"""Rules that mark topology (API-collected) entities as not monitored.

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface.

Table (migration 0240): ``topology_monitoring_rules``. A rule sets one or
more conditions and matches an entity that meets all of them:

  - ``provider`` (the source type) and ``org_ref`` (one organization or
    account): equal;
  - ``entity_type``: equal;
  - ``raw_status`` (the status as the vendor names it) and ``site``: equal,
    any case;
  - ``name_contains``: the entity's name contains the text, any case;
  - ``down_days``: the entity is down now, and has been for more than that
    many days, counted from ``down_since``: a collection that reads it as
    unknown does not restart the count. One that comes back up stops matching.

A rule that is turned off (``enabled`` 0) is kept and matches nothing.

Rules are matched to the stored state rows each time they are read
(``TopologyMuteIndex.match_rule`` in ``routes.db.topology_availability``),
so an entity collected later matches and nothing is stored per entity.

Timestamps are UTC ``YYYY-MM-DD HH:MM:SS`` text.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "TOPOLOGY_RULE_CONDITIONS",
    "clean_topology_rule_conditions",
    "create_topology_monitoring_rule",
    "delete_topology_monitoring_rule",
    "get_topology_monitoring_rule",
    "list_topology_monitoring_rules",
    "set_topology_monitoring_rule_enabled",
    "topology_rule_matches",
    "update_topology_monitoring_rule",
]

_FMT = "%Y-%m-%d %H:%M:%S"
_TEXT_CONDITIONS = ("provider", "entity_type", "raw_status", "site", "name_contains")
_NUMBER_CONDITIONS = ("org_ref", "down_days")
TOPOLOGY_RULE_CONDITIONS = ("provider", "org_ref", "entity_type", "raw_status", "site", "name_contains", "down_days")
_COLUMNS = f"id, {', '.join(TOPOLOGY_RULE_CONDITIONS)}, enabled, reason, created_by, created_at, updated_at"
# A century: any larger number overflows the date arithmetic sooner or later.
_DOWN_DAYS_MAX = 36500


def _now() -> str:
    return datetime.now(UTC).strftime(_FMT)


def _conditions(values: dict[str, Any]) -> tuple[Any, ...]:
    """The conditions of a rule in ``TOPOLOGY_RULE_CONDITIONS`` order, text
    trimmed. ``ValueError`` for an unknown one, when none is set, or for a
    ``down_days`` that is not 1 or more."""
    unknown = set(values) - set(TOPOLOGY_RULE_CONDITIONS)
    if unknown:
        raise ValueError(f"unknown rule condition: {', '.join(sorted(unknown))}")
    clean: dict[str, Any] = {k: str(values.get(k) or "").strip() for k in _TEXT_CONDITIONS}
    for key in _NUMBER_CONDITIONS:
        value = values.get(key)
        clean[key] = None if value is None or value == "" else int(value)
    if clean["down_days"] is not None and not 1 <= clean["down_days"] <= _DOWN_DAYS_MAX:
        raise ValueError(f"down_days must be 1 to {_DOWN_DAYS_MAX}")
    if all(v in ("", None) for v in clean.values()):
        raise ValueError("a rule needs at least one condition")
    return tuple(clean[k] for k in TOPOLOGY_RULE_CONDITIONS)


def clean_topology_rule_conditions(values: dict[str, Any]) -> dict[str, Any]:
    """``values`` as a rule would store them (every condition, text trimmed),
    for a preview. ``ValueError`` as for ``create_topology_monitoring_rule``."""
    return dict(zip(TOPOLOGY_RULE_CONDITIONS, _conditions(values), strict=True))


def topology_rule_matches(rule: dict, entity: dict, now: datetime) -> bool:
    """Whether ``entity`` (a state row) meets every condition ``rule`` sets,
    at ``now`` (UTC, no zone). A rule with none matches nothing. Pure."""

    def text(row: dict, key: str) -> str:
        return str(row.get(key) or "").strip()

    if all(rule.get(k) in ("", None) for k in TOPOLOGY_RULE_CONDITIONS):
        return False
    for key in ("provider", "entity_type"):
        if text(rule, key) and text(rule, key) != text(entity, key):
            return False
    if rule.get("org_ref") is not None and int(rule["org_ref"]) != int(entity.get("org_ref") or 0):
        return False
    for key in ("raw_status", "site"):
        if text(rule, key) and text(rule, key).casefold() != text(entity, key).casefold():
            return False
    if text(rule, "name_contains").casefold() not in text(entity, "name").casefold():
        return False
    if rule.get("down_days") is not None:
        if entity.get("state") != "down":
            return False
        try:
            started = text(entity, "down_since") or text(entity, "state_since")
            since = datetime.strptime(started[:19].replace("T", " "), _FMT)
        except ValueError:
            return False  # not known since when: still monitored
        return now - since > timedelta(days=int(rule["down_days"]))
    return True


async def _one(sql: str, params: tuple, *, write: bool = False) -> dict | None:
    db = await _dbcore.get_db(read_only=not write)
    try:
        cursor = await db.execute(sql, params)
        rows = rows_to_list(await cursor.fetchall())
        if write:
            await db.commit()
        return dict(rows[0]) if rows else None
    finally:
        await db.close()


async def create_topology_monitoring_rule(*, reason: str = "", created_by: str = "", **conditions: Any) -> dict:
    """Store a rule; ``conditions`` are ``TOPOLOGY_RULE_CONDITIONS``, at
    least one set (else ``ValueError``). The open alerts of what it matches
    are closed by ``topology_availability.close_not_monitored``."""
    now = _now()
    row = await _one(
        f"""INSERT INTO topology_monitoring_rules
            (provider, org_ref, entity_type, raw_status, site, name_contains, down_days,
             reason, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING {_COLUMNS}""",  # nosec B608 - fixed columns
        (*_conditions(conditions), str(reason).strip(), str(created_by), now, now),
        write=True,
    )
    assert row is not None  # nosec B101 - an INSERT ... RETURNING returns its row
    return row


async def update_topology_monitoring_rule(
    rule_id: int, *, reason: str = "", previous: dict[str, Any] | None = None, **conditions: Any
) -> dict | None:
    """Replace the conditions and reason of a rule (one not given is no
    longer set). It keeps its id, author and creation time. ``None`` when it
    is gone; ``ValueError`` as for ``create_topology_monitoring_rule``.
    ``previous``, when given, is filled with the rule this change replaced."""
    values = (*_conditions(conditions), str(reason).strip(), _now(), int(rule_id))
    db = await _dbcore.get_db()
    try:
        # The row stays locked between the read and the write, so a change
        # saved at the same moment cannot come between them.
        async with db.atomic():
            cursor = await db.execute(
                f"SELECT {_COLUMNS} FROM topology_monitoring_rules WHERE id = ? FOR UPDATE",  # nosec B608 - fixed columns
                (int(rule_id),),
            )
            before = rows_to_list(await cursor.fetchall())
            cursor = await db.execute(
                f"""UPDATE topology_monitoring_rules
                    SET provider = ?, org_ref = ?, entity_type = ?, raw_status = ?, site = ?, name_contains = ?,
                        down_days = ?, reason = ?, updated_at = ?
                    WHERE id = ? RETURNING {_COLUMNS}""",  # nosec B608 - fixed columns
                values,
            )
            after = rows_to_list(await cursor.fetchall())
        await db.commit()
    finally:
        await db.close()
    if not after:
        return None
    if previous is not None:
        previous.update(before[0])
    return dict(after[0])


async def set_topology_monitoring_rule_enabled(rule_id: int, enabled: bool) -> dict | None:
    """Turn a rule on or off; its conditions stay. ``None`` when it is gone."""
    return await _one(
        f"UPDATE topology_monitoring_rules SET enabled = ?, updated_at = ? WHERE id = ? RETURNING {_COLUMNS}",  # nosec B608 - fixed columns
        (1 if enabled else 0, _now(), int(rule_id)),
        write=True,
    )


async def get_topology_monitoring_rule(rule_id: int) -> dict | None:
    return await _one(
        f"SELECT {_COLUMNS} FROM topology_monitoring_rules WHERE id = ?",  # nosec B608 - fixed columns
        (int(rule_id),),
    )


async def list_topology_monitoring_rules() -> list[dict]:
    """Every rule, oldest first: the order they are matched in."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT {_COLUMNS} FROM topology_monitoring_rules ORDER BY id"  # nosec B608 - fixed columns
        )
        return [dict(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def delete_topology_monitoring_rule(rule_id: int) -> bool:
    """Delete a rule. What it matched is monitored again; nothing is raised
    for what happened meanwhile."""
    row = await _one("DELETE FROM topology_monitoring_rules WHERE id = ? RETURNING id", (int(rule_id),), write=True)
    return row is not None
