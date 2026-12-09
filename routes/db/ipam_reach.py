"""IPAM reach rules: whether a range is routed across the network or stays
local at a site, for the sources that do not report it.

Star re-exported by routes/database.py. Table: ``ipam_reach_rules``
(migration 0182), one rule per subnet and site (``site_key`` ``''``: every
site). The rows carry the keys ``netcontrol.ipam_reach.match_rule`` reads
(``id``, ``subnet``, ``site_key``, ``reach``) plus ``site_label`` (the
site's name when the rule was saved), ``note`` and the stamps. The caller
cleans the values (canonical CIDR, a reach of ``RULE_REACHES``); a write
raises ``ValueError`` when the subnet and site have a rule already (the
API's 409). Timestamps are UTC ``YYYY-MM-DD HH:MM:SS`` text. Every write
is recorded in the change log (``tracks_changes``, type ``ipam_reach_rule``).
"""

from __future__ import annotations

import routes.database as _dbcore
from routes.database import _is_unique_violation, row_to_dict, rows_to_list
from routes.db.change_events import tracks_changes
from routes.db.custom_fields import _now

__all__ = [
    "create_ipam_reach_rule",
    "delete_ipam_reach_rule",
    "get_ipam_reach_rule",
    "list_ipam_reach_rules",
    "update_ipam_reach_rule",
]


def _taken(subnet: str, site_key: str, site_label: str) -> ValueError:
    where = (site_label or site_key) if site_key else "every site"
    return ValueError(f"{subnet} has a reach rule for {where} already.")


async def list_ipam_reach_rules() -> list[dict]:
    """Every rule, by subnet then site (the rules for every site first)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM ipam_reach_rules ORDER BY subnet, site_key, id")
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_ipam_reach_rule(rule_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM ipam_reach_rules WHERE id = ?", (int(rule_id),))
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


@tracks_changes("ipam_reach_rule", "create")
async def create_ipam_reach_rule(
    *, subnet: str, site_key: str, site_label: str, reach: str, note: str, user: str = ""
) -> dict:
    """Store a rule and return it. ``ValueError`` when the subnet and site
    have one already."""
    now = _now()
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO ipam_reach_rules
                   (subnet, site_key, site_label, reach, note, created_by, updated_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id""",
            (subnet, site_key, site_label, reach, note, user, user, now, now),
        )
        await db.commit()
        new_id = cursor.lastrowid
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise _taken(subnet, site_key, site_label) from exc
        raise
    finally:
        await db.close()
    rule = await get_ipam_reach_rule(int(new_id))
    if rule is None:  # pragma: no cover - the row was just written
        raise RuntimeError("reach rule vanished after write")
    return rule


@tracks_changes("ipam_reach_rule", "update", id_arg="rule_id")
async def update_ipam_reach_rule(
    rule_id: int, *, subnet: str, site_key: str, site_label: str, reach: str, note: str, user: str = ""
) -> dict | None:
    """Replace a rule's values; ``None`` when it does not exist,
    ``ValueError`` when another rule has that subnet and site."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE ipam_reach_rules
               SET subnet = ?, site_key = ?, site_label = ?, reach = ?, note = ?, updated_by = ?, updated_at = ?
               WHERE id = ?""",
            (subnet, site_key, site_label, reach, note, user, _now(), int(rule_id)),
        )
        await db.commit()
        found = cursor.rowcount > 0
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise _taken(subnet, site_key, site_label) from exc
        raise
    finally:
        await db.close()
    return await get_ipam_reach_rule(rule_id) if found else None


@tracks_changes("ipam_reach_rule", "delete", id_arg="rule_id")
async def delete_ipam_reach_rule(rule_id: int) -> dict | None:
    """Delete a rule; the deleted row, or ``None`` when it did not exist."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM ipam_reach_rules WHERE id = ? RETURNING *", (int(rule_id),))
        row = row_to_dict(await cursor.fetchone())
        await db.commit()
        return row
    finally:
        await db.close()
