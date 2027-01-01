"""Software version tracking persistence helpers.

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface.

Tables (migration 0067): ``software_versions`` (the current version of
every tracked device), ``software_version_history`` (every version a
device was seen on and when), ``software_advisories`` (what to check
versions against), ``software_alerts`` (which device matches which
advisory) and ``software_settings`` (key/value). Migration 0185 adds
``software_advisories.kind`` (``advisory`` or ``field-notice``: a Cisco
field notice, matched alike) and ``bug_ids_json`` (Cisco bug IDs).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime

from netcontrol.integrations.software.versions import (
    ADVISORY_KINDS,
    CONFIRMED,
    UNCONFIRMED,
    advisory_match_confidence,
    advisory_search_terms,
    find_advisory_matches,
    psirt_releases,
)

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.inventory import group_ids_condition

__all__ = [
    "list_hosts_for_software",
    "replace_software_versions",
    "list_software_versions",
    "list_recent_version_changes",
    "get_software_history",
    "list_software_advisories",
    "get_software_advisory",
    "upsert_software_advisory",
    "delete_software_advisory",
    "rename_software_advisory",
    "sync_software_alerts",
    "list_software_alerts",
    "acknowledge_software_alert",
    "count_open_alerts_by_device",
    "software_alert_summary",
    "software_device_alert_counts",
    "get_software_settings",
    "set_software_settings",
    "apply_advisory_enrichment",
    "list_cve_enrichment",
    "store_cve_kev",
    "store_cve_lookup",
    "store_cve_lookup_error",
]

_DEVICE_FIELDS = (
    "source",
    "org_ref",
    "host_id",
    "name",
    "model",
    "serial",
    "site",
    "org_name",
    "platform",
    "version",
    "raw_version",
    # Migration 0130: a newer major release the device reports as available.
    "major_upgrade",
    # Migration 0236: the hardware end-of-sale / end-of-support status the
    # vendor reports for the device ('' when none), and its dates.
    "eox_status",
    "eox_end_of_sale",
    "eox_end_of_support",
)
# ``device_keys`` (migration 0091): the tracked devices an advisory is
# limited to; empty means every device it otherwise matches. ``bug_ids``
# (migration 0185): the Cisco bug IDs it names. ``psirt_releases``
# (migration 0290): the platform:version pairs confirmed by Cisco.
_ADVISORY_LISTS = ("affected_versions", "fixed_versions", "cves", "device_keys", "bug_ids", "psirt_releases")
_ADVISORY_FIELDS = (
    "source",
    "title",
    "severity",
    "cvss",
    "platform",
    "product_match",
    "affected_versions_json",
    "fixed_versions_json",
    "cves_json",
    "device_keys_json",
    "url",
    "published",
    "summary",
    "enabled",
    # Migration 0129: where the severity and the CVSS score come from.
    "severity_source",
    "cvss_source",
    # Migration 0185: the kind of catalogue entry and its Cisco bug IDs.
    "kind",
    "bug_ids_json",
    "psirt_releases_json",
)
# The severity sources CVE enrichment may change (``default``: the source
# gave none; ``enriched``: set by enrichment). ``vendor`` and ``admin`` are kept.
_ENRICHABLE_SEVERITY = ("default", "enriched")
_SEVERITY_SOURCES = ("default", "enriched", "vendor", "admin")
_SEVERITY_CASE = (
    "CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END"
)
_ALERT_COUNTS = "severity, COUNT(*) AS n, SUM(CASE WHEN acknowledged_at = '' THEN 1 ELSE 0 END) AS unacked"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _device_values(entry: dict) -> tuple:
    return tuple(
        (int(entry.get(field) or 0) if field == "org_ref" else entry.get(field))
        if field in ("org_ref", "host_id")
        else str(entry.get(field) or "")
        for field in _DEVICE_FIELDS
    )


# ── Versions ─────────────────────────────────────────────────────────────────


async def list_hosts_for_software() -> list[dict]:
    """Every inventory host with the fields the tracker classifies on."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT h.id, h.hostname, h.ip_address, h.device_type, h.model, h.software_version,
                      h.serial_number, g.name AS group_name
               FROM hosts h
               LEFT JOIN inventory_groups g ON g.id = h.group_id
               ORDER BY h.hostname, h.id"""
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def replace_software_versions(entries: list[dict]) -> dict:
    """Make ``entries`` the complete set of tracked devices, in one
    transaction.

    A device seen again keeps its ``first_seen``; one whose version differs
    from last time records the previous version and the moment of change
    and gets a new history row (the old one is closed); a device that is
    no longer reported is removed and its history closed. Returns the
    counts and the list of version changes.
    """
    now = _now()
    wanted: dict[str, dict] = {}
    for entry in entries:
        key = str(entry.get("device_key") or "")
        if key:
            wanted[key] = entry
    added = changed = removed = 0
    changes: list[dict] = []
    columns = ", ".join(_DEVICE_FIELDS)
    marks = ", ".join("?" for _ in _DEVICE_FIELDS)
    assignments = ", ".join(f"{field} = ?" for field in _DEVICE_FIELDS)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("SELECT device_key, version, name, platform FROM software_versions")
        existing = {row["device_key"]: row for row in rows_to_list(await cursor.fetchall())}
        for key, entry in wanted.items():
            values = _device_values(entry)
            old = existing.get(key)
            if old is None:
                await db.execute(
                    f"INSERT INTO software_versions (device_key, {columns}, first_seen, last_seen) VALUES (?, {marks}, ?, ?)",
                    (key, *values, now, now),
                )
                await _open_history(db, key, entry, now)
                added += 1
            elif old["version"] != str(entry.get("version") or ""):
                await db.execute(
                    f"UPDATE software_versions SET {assignments}, previous_version = ?, changed_at = ?, last_seen = ? "
                    "WHERE device_key = ?",
                    (*values, old["version"], now, now, key),
                )
                await db.execute(
                    "UPDATE software_version_history SET seen_until = ? WHERE device_key = ? AND seen_until = ''",
                    (now, key),
                )
                await _open_history(db, key, entry, now)
                changed += 1
                changes.append(
                    {
                        "device_key": key,
                        "name": str(entry.get("name") or ""),
                        "platform": str(entry.get("platform") or ""),
                        "from_version": old["version"],
                        "to_version": str(entry.get("version") or ""),
                    }
                )
            else:
                await db.execute(
                    f"UPDATE software_versions SET {assignments}, last_seen = ? WHERE device_key = ?",
                    (*values, now, key),
                )
        for key in set(existing) - set(wanted):
            await db.execute("DELETE FROM software_versions WHERE device_key = ?", (key,))
            await db.execute(
                "UPDATE software_version_history SET seen_until = ? WHERE device_key = ? AND seen_until = ''",
                (now, key),
            )
            removed += 1
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()
    return {
        "devices": len(wanted),
        "added": added,
        "changed": changed,
        "removed": removed,
        "changes": changes,
        "refreshed_at": now,
    }


async def _open_history(db, key: str, entry: dict, now: str) -> None:
    await db.execute(
        "INSERT INTO software_version_history (device_key, name, platform, version, seen_from, seen_until) "
        "VALUES (?, ?, ?, ?, ?, '')",
        (key, str(entry.get("name") or ""), str(entry.get("platform") or ""), str(entry.get("version") or ""), now),
    )


async def list_software_versions(
    platform: str = "", source: str = "", search: str = "", *, match_advisories: bool = False
) -> list[dict]:
    """Every tracked device, by name. ``search`` matches name, model,
    serial, site, organization or version; with ``match_advisories`` also
    the ID, a CVE or a Cisco bug ID of an advisory the device has an open
    alert for (the Software page's search)."""
    clauses: list[str] = []
    params: list = []
    if platform:
        clauses.append("platform = ?")
        params.append(platform)
    if source:
        clauses.append("source = ?")
        params.append(source)
    if search.strip():
        pattern = f"%{search.strip().lower()}%"
        device_match = (
            "LOWER(name) LIKE ? OR LOWER(model) LIKE ? OR LOWER(serial) LIKE ? OR LOWER(site) LIKE ? "
            "OR LOWER(org_name) LIKE ? OR LOWER(version) LIKE ?"
        )
        params.extend([pattern] * 6)
        if match_advisories:
            for term in advisory_search_terms(search):
                device_match += (
                    " OR device_key IN (SELECT a.device_key FROM software_alerts a "
                    "JOIN software_advisories adv ON adv.advisory_id = a.advisory_id WHERE a.resolved_at = '' "
                    "AND (LOWER(adv.advisory_id) LIKE ? OR LOWER(adv.cves_json) LIKE ? "
                    "OR LOWER(adv.bug_ids_json) LIKE ?))"
                )
                params.extend([f"%{term}%"] * 3)
        clauses.append(f"({device_match})")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT * FROM software_versions {where} ORDER BY LOWER(name), device_key", tuple(params)
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


def _host_scope(group_ids: Iterable[int] | None, column: str = "host_id") -> tuple[str, tuple]:
    """``" AND <condition>"`` keeping rows whose host ``column`` is a host of
    the inventory groups ``group_ids`` (``("", ())`` for ``None``)."""
    if group_ids is None:
        return "", ()
    scope_sql, scope_params = group_ids_condition("group_id", group_ids)
    return f" AND {column} IN (SELECT id FROM hosts WHERE {scope_sql})", scope_params


async def list_recent_version_changes(limit: int = 50, group_ids: Iterable[int] | None = None) -> list[dict]:
    """Devices whose version changed, most recent change first; ``group_ids``:
    only hosts of those inventory groups."""
    scope_sql, scope_params = _host_scope(group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT device_key, name, platform, model, site, source, previous_version, version, changed_at "
            f"FROM software_versions WHERE changed_at <> ''{scope_sql} ORDER BY changed_at DESC, name LIMIT ?",
            (*scope_params, max(1, int(limit))),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_software_history(device_key: str, limit: int = 100) -> list[dict]:
    """The versions one device was seen on, newest first."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT version, platform, seen_from, seen_until FROM software_version_history "
            "WHERE device_key = ? ORDER BY seen_from DESC, id DESC LIMIT ?",
            (device_key, max(1, int(limit))),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


# ── Advisories ───────────────────────────────────────────────────────────────


def _parse_list(raw) -> list[str]:
    try:
        items = json.loads(raw or "[]")
    except TypeError, ValueError:
        return []
    return [str(item) for item in items if str(item).strip()] if isinstance(items, list) else []


def _advisory_row(row) -> dict | None:
    advisory = row_to_dict(row)
    if advisory is None:
        return None
    for name in _ADVISORY_LISTS:
        advisory[name] = _parse_list(advisory.pop(f"{name}_json", "[]"))
    advisory["kind"] = advisory.get("kind") or ADVISORY_KINDS[0]
    advisory["enabled"] = bool(advisory.get("enabled"))
    advisory["known_exploited"] = bool(advisory.get("known_exploited"))
    return advisory


def _settle_sources(advisory: dict, existing: dict | None, override_severity: bool) -> None:
    """Fill ``severity_source`` and ``cvss_source`` of an advisory about to
    be stored, keeping what must survive the write.

    Unless ``override_severity`` (an administrator's create, edit or
    import), a stored ``admin`` severity is kept against any other source,
    and an ``enriched`` one against a ``default`` one (a sync that has no
    severity of its own, such as the OPNsense audit). A score filled in by
    enrichment (``cvss_source`` ``nvd``) is kept when the write has none.
    """
    source = str(advisory.get("severity_source") or "default")
    if source not in _SEVERITY_SOURCES:
        source = "default"
    stored = str((existing or {}).get("severity_source") or "")
    if (
        existing
        and not override_severity
        and ((stored == "admin" and source != "admin") or (stored == "enriched" and source == "default"))
    ):
        advisory["severity"] = existing.get("severity") or advisory.get("severity")
        source = stored
    advisory["severity_source"] = source
    if advisory.get("cvss") is None:
        if existing and existing.get("cvss_source") == "nvd" and existing.get("cvss") is not None:
            advisory["cvss"], advisory["cvss_source"] = existing["cvss"], "nvd"
        else:
            advisory["cvss_source"] = ""
    elif advisory.get("cvss_source") != "nvd":
        advisory["cvss_source"] = ""


def _advisory_values(advisory: dict) -> tuple:
    values = []
    for field in _ADVISORY_FIELDS:
        if field.endswith("_json"):
            values.append(json.dumps(list(advisory.get(field[:-5]) or [])))
        elif field == "cvss":
            values.append(advisory.get("cvss"))
        elif field == "enabled":
            values.append(1 if advisory.get("enabled", True) else 0)
        else:
            values.append(str(advisory.get(field) or ""))
    return tuple(values)


async def list_software_advisories(enabled_only: bool = False) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT * FROM software_advisories {'WHERE enabled = 1' if enabled_only else ''} "
            f"ORDER BY {_SEVERITY_CASE}, published DESC, advisory_id"
        )
        return [a for a in (_advisory_row(row) for row in await cursor.fetchall()) if a]
    finally:
        await db.close()


async def get_software_advisory(advisory_id: str) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM software_advisories WHERE advisory_id = ?", (advisory_id,))
        return _advisory_row(await cursor.fetchone())
    finally:
        await db.close()


async def upsert_software_advisory(
    advisory: dict, *, merge_lists: bool = False, override_severity: bool = False
) -> dict | None:
    """Create or replace an advisory by ``advisory_id``.

    With ``merge_lists`` the affected versions, PSIRT releases, fixes and CVEs
    already stored are kept and the new ones added, which is how a PSIRT
    sync accumulates the versions Cisco answered for one advisory.
    An advisory without a ``device_keys`` field keeps the stored one (an
    edit or a PSIRT sync never widens or narrows a device scope), and one
    without ``bug_ids`` or a known ``kind`` keeps the stored ones (a sync
    that knows nothing of them never clears them); a new one is of kind
    ``advisory``.
    ``severity_source`` (``default`` when missing) says where the severity
    comes from; an administrator's severity and the values CVE enrichment
    filled in survive a sync's write (see ``_settle_sources``), and
    ``override_severity`` is for the administrator's own writes.
    The KEV fields are only written by :func:`apply_advisory_enrichment`.
    """
    advisory = dict(advisory)
    advisory_id = str(advisory.get("advisory_id") or "").strip()
    if not advisory_id:
        return None
    advisory["advisory_id"] = advisory_id
    now = _now()
    existing = await get_software_advisory(advisory_id)
    if existing and advisory.get("source") == existing.get("source") == "cisco-psirt":
        # Capture a legacy single-platform answer before a second OS clears
        # its platform. An edit to the catalogue must also retain the evidence.
        existing["psirt_releases"] = psirt_releases(existing)
        advisory.setdefault("psirt_releases", existing["psirt_releases"])
    for name in ("device_keys", "bug_ids"):
        if name not in advisory:
            advisory[name] = list((existing or {}).get(name) or [])
    if advisory.get("kind") not in ADVISORY_KINDS:
        advisory["kind"] = (existing or {}).get("kind") or ADVISORY_KINDS[0]
    if merge_lists:
        if existing:
            for name in _ADVISORY_LISTS:
                merged = list(existing.get(name) or [])
                merged.extend(item for item in advisory.get(name) or [] if item not in merged)
                advisory[name] = merged
            advisory.setdefault("enabled", existing.get("enabled", True))
    _settle_sources(advisory, existing, override_severity)
    columns = ", ".join(_ADVISORY_FIELDS)
    marks = ", ".join("?" for _ in _ADVISORY_FIELDS)
    updates = ", ".join(f"{field} = excluded.{field}" for field in _ADVISORY_FIELDS)
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"""INSERT INTO software_advisories (advisory_id, {columns}, created_at, updated_at)
                VALUES (?, {marks}, ?, ?)
                ON CONFLICT(advisory_id) DO UPDATE SET {updates}, updated_at = excluded.updated_at""",
            (advisory_id, *_advisory_values(advisory), now, now),
        )
        await db.commit()
    finally:
        await db.close()
    return await get_software_advisory(advisory_id)


async def apply_advisory_enrichment(advisory_id: str, fields: dict) -> bool:
    """Store what CVE enrichment derived for one advisory (see
    ``netcontrol.integrations.software.cve_enrichment.advisory_enrichment``).

    The severity is only written while the stored one is still a
    ``default`` or ``enriched`` one and the score only while the stored one
    is missing or from NVD, so an administrator's edit made while the run
    was under way is never overwritten.
    """
    enrichable = ", ".join(f"'{source}'" for source in _ENRICHABLE_SEVERITY)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE software_advisories SET
                   severity = CASE WHEN severity_source IN ({enrichable}) THEN ? ELSE severity END,
                   severity_source = CASE WHEN severity_source IN ({enrichable}) THEN ? ELSE severity_source END,
                   cvss = CASE WHEN cvss IS NULL OR cvss_source = 'nvd' THEN ? ELSE cvss END,
                   cvss_source = CASE WHEN cvss IS NULL OR cvss_source = 'nvd' THEN ? ELSE cvss_source END,
                   known_exploited = ?, kev_date_added = ?, kev_due_date = ?, kev_ransomware = ?,
                   enriched_at = ?
               WHERE advisory_id = ?""",
            (
                str(fields.get("severity") or "medium"),
                str(fields.get("severity_source") or "default"),
                fields.get("cvss"),
                str(fields.get("cvss_source") or ""),
                1 if fields.get("known_exploited") else 0,
                str(fields.get("kev_date_added") or ""),
                str(fields.get("kev_due_date") or ""),
                str(fields.get("kev_ransomware") or ""),
                _now(),
                advisory_id,
            ),
        )
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()


async def delete_software_advisory(advisory_id: str) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM software_advisories WHERE advisory_id = ?", (advisory_id,))
        await db.execute("DELETE FROM software_alerts WHERE advisory_id = ?", (advisory_id,))
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()


async def rename_software_advisory(old_id: str, new_id: str) -> bool:
    """Give an advisory a new ID, keeping everything stored with it: the KEV
    and enrichment fields, and its alerts (acknowledgements included), which
    follow it. When ``new_id`` is already taken that record stays as it is, the
    old one's alerts that it has no alert for move over, and the old record goes.
    Returns whether ``old_id`` existed."""
    if old_id == new_id:
        return False
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("SELECT 1 FROM software_advisories WHERE advisory_id = ?", (old_id,))
        if not await cursor.fetchone():
            return False
        cursor = await db.execute("SELECT 1 FROM software_advisories WHERE advisory_id = ?", (new_id,))
        if await cursor.fetchone():
            await db.execute("DELETE FROM software_advisories WHERE advisory_id = ?", (old_id,))
            await db.execute(
                """DELETE FROM software_alerts WHERE advisory_id = ? AND device_key IN
                   (SELECT device_key FROM software_alerts WHERE advisory_id = ?)""",
                (old_id, new_id),
            )
        else:
            await db.execute("UPDATE software_advisories SET advisory_id = ? WHERE advisory_id = ?", (new_id, old_id))
        await db.execute("UPDATE software_alerts SET advisory_id = ? WHERE advisory_id = ?", (new_id, old_id))
        await db.commit()
        return True
    finally:
        await db.close()


# ── Alerts ───────────────────────────────────────────────────────────────────


_ALERT_SYNC_LOCK_KEY = 0x5357414C  # SWAL


async def retire_aci_software(db, org_ref: int) -> None:
    """Retire one source in the access edit/delete transaction, retaining closed history."""
    # Serialize against a matcher that already read the old device set.
    await db.execute("SELECT pg_advisory_xact_lock(?)", (_ALERT_SYNC_LOCK_KEY,))
    prefix = f"cisco_aci:{org_ref}:"
    now = _now()
    await db.execute(
        "UPDATE software_alerts SET resolved_at = ? WHERE resolved_at = '' AND starts_with(device_key, ?)",
        (now, prefix),
    )
    await db.execute(
        "UPDATE software_version_history SET seen_until = ? WHERE seen_until = '' AND starts_with(device_key, ?)",
        (now, prefix),
    )
    await db.execute("DELETE FROM software_versions WHERE source = ? AND org_ref = ?", ("cisco_aci", org_ref))


async def sync_software_alerts(matches: list[dict] | None) -> dict:
    """Pass ``None`` to evaluate current devices and advisories under the lock.
    An explicit list supplies the complete match set (empty resolves all).

    Make ``matches`` (device, advisory, severity and match confidence) the
    set of open alerts: a new match opens an alert, a match that was
    resolved earlier reopens it (unacknowledged again), and an open alert
    that no longer matches is resolved. Only an open match becoming confirmed
    is listed as ``escalated`` for notification, never a severity change."""
    db = await _dbcore.get_db()
    try:
        # Lock before reading either input: a waiting refresh must not replay
        # an old wildcard over a confirmation committed by a feed sync.
        async with db.atomic():
            await db.execute("SELECT pg_advisory_xact_lock(?)", (_ALERT_SYNC_LOCK_KEY,))
            if matches is None:
                devices = await list_software_versions()
                advisories = await list_software_advisories(enabled_only=True)
                matches = find_advisory_matches(devices, advisories)
        now = _now()
        cursor = await db.execute("SELECT id, device_key, advisory_id, match_confidence, resolved_at FROM software_alerts")
        existing = {(row["device_key"], row["advisory_id"]): row for row in rows_to_list(await cursor.fetchall())}
        new: list[dict] = []
        reopened: list[dict] = []
        escalated: list[dict] = []
        seen: set[tuple[str, str]] = set()
        for match in matches:
            key = (str(match["device_key"]), str(match["advisory_id"]))
            if key in seen:
                continue
            seen.add(key)
            severity = str(match.get("severity") or "medium")
            confidence = match.get("match_confidence") or CONFIRMED
            alert = {"device_key": key[0], "advisory_id": key[1], "severity": severity, "match_confidence": confidence}
            row = existing.get(key)
            if row is None:
                cursor = await db.execute(
                    "INSERT INTO software_alerts (device_key, advisory_id, severity, match_confidence, first_seen, last_seen) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (*key, severity, confidence, now, now),
                )
                new.append({"id": cursor.lastrowid, **alert})
            elif row["resolved_at"]:
                await db.execute(
                    "UPDATE software_alerts SET resolved_at = '', acknowledged_at = '', acknowledged_by = '', "
                    "severity = ?, match_confidence = ?, last_seen = ? WHERE id = ?",
                    (severity, confidence, now, row["id"]),
                )
                reopened.append({"id": row["id"], **alert})
            else:
                await db.execute(
                    "UPDATE software_alerts SET severity = ?, match_confidence = ?, last_seen = ? WHERE id = ?",
                    (severity, confidence, now, row["id"]),
                )
                if row["match_confidence"] == UNCONFIRMED and confidence == CONFIRMED:
                    escalated.append({"id": row["id"], **alert})
        resolved = 0
        for key, row in existing.items():
            if key not in seen and not row["resolved_at"]:
                await db.execute("UPDATE software_alerts SET resolved_at = ? WHERE id = ?", (now, row["id"]))
                resolved += 1
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()
    return {"new": new, "reopened": reopened, "escalated": escalated, "resolved": resolved, "open": len(seen)}


async def list_software_alerts(
    include_resolved: bool = False,
    limit: int | None = 500,
    *,
    alert_id: int | None = None,
    device_key: str | None = None,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """Alerts with their advisory and device, most severe and newest first.
    ``alert_id``: that alert only; ``device_key``: those of that tracked
    device only; ``group_ids``: only those of hosts in these inventory groups
    (all before the limit)."""
    clauses = [] if include_resolved else ["a.resolved_at = ''"]
    params: list = []
    if device_key is not None:
        clauses.append("a.device_key = ?")
        params.append(str(device_key))
    if alert_id is not None:
        clauses.append("a.id = ?")
        params.append(int(alert_id))
    scope_sql, scope_params = _host_scope(group_ids, "v.host_id")
    if scope_sql:
        clauses.append(scope_sql.removeprefix(" AND "))
        params.extend(scope_params)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    limit_sql = ""
    if limit is not None:
        limit_sql = "LIMIT ?"
        params.append(max(1, int(limit)))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT a.id, a.device_key, a.advisory_id, a.severity, a.first_seen, a.last_seen,
                       a.acknowledged_at, a.acknowledged_by, a.resolved_at,
                       adv.title, adv.url, adv.cvss, adv.source AS advisory_source,
                       adv.fixed_versions_json, adv.cves_json, adv.severity_source, adv.cvss_source,
                       adv.known_exploited, adv.kev_date_added, adv.kev_due_date, adv.kev_ransomware,
                       adv.kind, adv.bug_ids_json, adv.affected_versions_json,
                       v.name AS device_name, v.model, v.version, v.platform, v.site, v.org_name,
                       v.source AS device_source, v.host_id
                FROM software_alerts a
                LEFT JOIN software_advisories adv ON adv.advisory_id = a.advisory_id
                LEFT JOIN software_versions v ON v.device_key = a.device_key
                {where}
                ORDER BY {_SEVERITY_CASE.replace("severity", "a.severity")}, a.first_seen DESC, a.id DESC
                {limit_sql}""",
            tuple(params),
        )
        alerts = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for alert in alerts:
        alert["fixed_versions"] = _parse_list(alert.pop("fixed_versions_json", "[]"))
        alert["cves"] = _parse_list(alert.pop("cves_json", "[]"))
        alert["bug_ids"] = _parse_list(alert.pop("bug_ids_json", "[]"))
        # An advisory that names no affected version is an unconfirmed match.
        alert["match_confidence"] = advisory_match_confidence(
            {
                "source": alert.get("advisory_source"),
                "affected_versions": _parse_list(alert.pop("affected_versions_json", "[]")),
            }
        )
        alert["match_note"] = "Affected version not stated by Cisco" if alert["match_confidence"] == UNCONFIRMED else ""
        alert["kind"] = alert.get("kind") or ADVISORY_KINDS[0]
        alert["title"] = alert.get("title") or alert["advisory_id"]
        alert["acknowledged"] = bool(alert.get("acknowledged_at"))
        alert["resolved"] = bool(alert.get("resolved_at"))
        alert["known_exploited"] = bool(alert.get("known_exploited"))
        for name in ("severity_source", "cvss_source", "kev_date_added", "kev_due_date", "kev_ransomware"):
            alert[name] = alert.get(name) or ""
    return alerts


async def acknowledge_software_alert(alert_id: int, user: str) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE software_alerts SET acknowledged_at = ?, acknowledged_by = ? WHERE id = ? AND resolved_at = ''",
            (_now(), str(user or ""), int(alert_id)),
        )
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()


async def count_open_alerts_by_device() -> dict[str, dict]:
    """Open totals, counts by severity and worst severity for each device with open alerts."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT device_key, {_ALERT_COUNTS} FROM software_alerts WHERE resolved_at = '' "
            f"GROUP BY device_key, severity ORDER BY {_SEVERITY_CASE}"
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    counts: dict[str, dict] = {}
    for row in rows:
        entry = counts.setdefault(
            row["device_key"], {"count": 0, "worst": row["severity"], "unacknowledged": 0, "by_severity": {}}
        )
        entry["by_severity"][row["severity"]] = row["n"]
        entry["count"] += row["n"]
        entry["unacknowledged"] += row["unacked"]
    return counts


async def software_alert_summary(group_ids: Iterable[int] | None = None) -> dict:
    """Open alert counts; ``group_ids``: of the hosts in those inventory groups."""
    host_sql, scope_params = _host_scope(group_ids)
    scope_sql = (
        f" AND device_key IN (SELECT device_key FROM software_versions WHERE 1 = 1{host_sql})" if host_sql else ""
    )
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT {_ALERT_COUNTS} FROM software_alerts WHERE resolved_at = ''{scope_sql} GROUP BY severity",
            scope_params,
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    by_severity = {row["severity"]: int(row["n"] or 0) for row in rows}
    return {
        "open": sum(by_severity.values()),
        "unacknowledged": sum(int(row["unacked"] or 0) for row in rows),
        "by_severity": by_severity,
    }


async def software_device_alert_counts(group_ids: Iterable[int] | None = None) -> dict[str, int]:
    """Tracked devices (``tracked``), those with an open (unresolved)
    advisory alert (``with_open``) and those with an open critical or high
    one (``with_critical``, the overview's ``critical_alerts`` severities);
    ``group_ids``: only the hosts of those inventory groups."""
    host_sql, scope_params = _host_scope(group_ids, "v.host_id")
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT COUNT(*) AS tracked, "
            "SUM(CASE WHEN EXISTS (SELECT 1 FROM software_alerts a WHERE a.device_key = v.device_key "
            "AND a.resolved_at = '') THEN 1 ELSE 0 END) AS with_open, "
            "SUM(CASE WHEN EXISTS (SELECT 1 FROM software_alerts a WHERE a.device_key = v.device_key "
            "AND a.resolved_at = '' AND a.severity IN ('critical', 'high')) THEN 1 ELSE 0 END) AS with_critical "
            f"FROM software_versions v WHERE 1 = 1{host_sql}",  # noqa: S608  # nosec B608 - fixed SQL, placeholders only
            scope_params,
        )
        row = row_to_dict(await cursor.fetchone()) or {}
    finally:
        await db.close()
    return {key: int(row.get(key) or 0) for key in ("tracked", "with_open", "with_critical")}


# ── Settings ─────────────────────────────────────────────────────────────────


async def get_software_settings() -> dict[str, str]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT key, value FROM software_settings")
        return {row["key"]: row["value"] for row in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def set_software_settings(values: dict[str, str]) -> None:
    if not values:
        return
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            "INSERT INTO software_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(str(key), str(value if value is not None else "")) for key, value in values.items()],
        )
        await db.commit()
    finally:
        await db.close()


# ── CVE enrichment cache (migration 0129) ────────────────────────────────────

_CVE_LOOKUP_FIELDS = ("lookup_state", "nvd_status", "cvss", "cvss_severity", "cvss_vector", "cvss_version")


async def list_cve_enrichment() -> dict[str, dict]:
    """``cve_id`` -> the cached NVD answer and KEV flag of every CVE."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM cve_enrichment")
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for row in rows:
        row["known_exploited"] = bool(row.get("known_exploited"))
    return {row["cve_id"]: row for row in rows}


async def store_cve_kev(cve_ids: Iterable[str], catalog: dict[str, dict], checked_at: str) -> int:
    """Record for every CVE of ``cve_ids`` whether the KEV ``catalog``
    (``cve_id`` -> ``date_added``, ``due_date``, ``ransomware``) lists it.
    Returns how many are listed."""
    rows = []
    for cve in cve_ids:
        entry = catalog.get(cve)
        rows.append(
            (
                cve,
                1 if entry else 0,
                str((entry or {}).get("date_added") or ""),
                str((entry or {}).get("due_date") or ""),
                str((entry or {}).get("ransomware") or ""),
                checked_at,
            )
        )
    if not rows:
        return 0
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            "INSERT INTO cve_enrichment (cve_id, known_exploited, kev_date_added, kev_due_date, kev_ransomware, "
            "kev_checked_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(cve_id) DO UPDATE SET "
            "known_exploited = excluded.known_exploited, kev_date_added = excluded.kev_date_added, "
            "kev_due_date = excluded.kev_due_date, kev_ransomware = excluded.kev_ransomware, "
            "kev_checked_at = excluded.kev_checked_at",
            rows,
        )
        await db.commit()
    finally:
        await db.close()
    return sum(row[1] for row in rows)


async def store_cve_lookup(entry: dict, checked_at: str) -> None:
    """Store one NVD answer (``cve_id`` and the lookup fields) and clear
    the CVE's last error; the KEV fields are left as they are."""
    columns = ", ".join(_CVE_LOOKUP_FIELDS)
    marks = ", ".join("?" for _ in _CVE_LOOKUP_FIELDS)
    updates = ", ".join(f"{field} = excluded.{field}" for field in _CVE_LOOKUP_FIELDS)
    values = tuple(entry.get(field) if field == "cvss" else str(entry.get(field) or "") for field in _CVE_LOOKUP_FIELDS)
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"INSERT INTO cve_enrichment (cve_id, {columns}, nvd_checked_at, last_error) VALUES (?, {marks}, ?, '') "
            f"ON CONFLICT(cve_id) DO UPDATE SET {updates}, nvd_checked_at = excluded.nvd_checked_at, last_error = ''",
            (str(entry["cve_id"]), *values, checked_at),
        )
        await db.commit()
    finally:
        await db.close()


async def store_cve_lookup_error(cve_id: str, error: str) -> None:
    """Note a failed NVD lookup; what was stored before is kept (and the CVE
    stays due, so the next run asks again)."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "INSERT INTO cve_enrichment (cve_id, last_error) VALUES (?, ?) "
            "ON CONFLICT(cve_id) DO UPDATE SET last_error = excluded.last_error",
            (str(cve_id), str(error or "")[:300]),
        )
        await db.commit()
    finally:
        await db.close()
