"""Meraki topology persistence helpers.

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from netcontrol.integrations.cisco_aci.config import Capture

import routes.database as _dbcore
from routes.database import (
    _LOGGER,
    _is_unique_violation,
    _safe_dynamic_update,
    row_to_dict,
    rows_to_list,
)
from routes.db.endpoint_tracking import note_known_addresses

__all__ = [
    "create_meraki_org",
    "get_meraki_org",
    "get_meraki_org_by_name",
    "get_device_source_candidates",
    "list_meraki_orgs",
    "MerakiOrgChanged",
    "aci_access_revisions",
    "aci_monitoring_lock",
    "latest_aci_config",
    "list_aci_config_versions",
    "aci_config_range",
    "update_meraki_org",
    "delete_meraki_org",
    "get_meraki_org_api_key",
    "missing_source_api_key_reason",
    "SOURCE_API_KEY_UNREADABLE",
    "create_meraki_snapshot",
    "list_meraki_snapshots",
    "get_latest_meraki_snapshot_ids",
    "get_meraki_snapshot_ids_as_of",
    "get_meraki_snapshot",
    "delete_meraki_snapshot",
    "prune_meraki_snapshots",
    "upsert_meraki_clients",
    "search_meraki_clients",
    "list_described_meraki_clients",
    "get_meraki_client_stats",
    "cleanup_stale_meraki_clients",
]

# Columns safe to hand to callers: everything except the encrypted API key.
_ORG_COLUMNS = (
    "id, name, provider, org_id, base_url, options_json, last_build_at, last_build_status, "
    "last_build_message, auto_collect, collect_interval_seconds, status_interval_seconds, created_by, created_at, "
    "updated_at, unreachable_since, address_unread, "
    "(api_key_enc <> '') AS has_api_key"
)
_SNAPSHOT_META_COLUMNS = "id, org_ref, summary_json, warning_count, duration_seconds, built_by, created_at"


def _encrypt_key(api_key: str) -> str:
    if not api_key:
        return ""
    from routes.crypto import encrypt

    return encrypt(api_key)


def _stamp_param(value: str) -> str | datetime:
    """Bind an ISO-8601 stamp: a TIMESTAMPTZ column wants a datetime
    (naive means UTC)."""
    stamp = datetime.fromisoformat(value)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def _iso_stamps(row: dict, *columns: str) -> None:
    """Hand out TIMESTAMPTZ columns as ISO strings. The pool reads them as
    PostgreSQL's text (``2026-01-02 03:04:05.123456+00``, see
    ``routes.database._pool_connection_options``); a datetime is taken too."""
    for column in columns:
        value = row.get(column)
        if isinstance(value, str) and value:
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                continue
        if isinstance(value, datetime):
            row[column] = value.isoformat()


def _org_row(row) -> dict | None:
    org = row_to_dict(row)
    if org is None:
        return None
    _iso_stamps(org, "last_build_at", "created_at", "updated_at")
    org["has_api_key"] = bool(org.get("has_api_key"))
    org["auto_collect"] = bool(org.get("auto_collect", 1))
    org["collect_interval_seconds"] = int(org.get("collect_interval_seconds") or 0)
    # NULL: the global source status interval (migration 0168).
    own = org.get("status_interval_seconds")
    org["status_interval_seconds"] = None if own is None else int(own)
    try:
        org["options"] = json.loads(org.pop("options_json", None) or "{}")
    except TypeError, ValueError:
        org["options"] = {}
    return org


def _snapshot_meta(row: dict) -> dict:
    _iso_stamps(row, "created_at")
    try:
        row["summary"] = json.loads(row.pop("summary_json", None) or "{}")
    except TypeError, ValueError:
        row["summary"] = {}
    return row


async def create_meraki_org(
    name: str,
    *,
    provider: str = "meraki",
    org_id: str = "",
    base_url: str = "",
    api_key: str = "",
    options: dict | None = None,
    auto_collect: bool = True,
    collect_interval_seconds: int = 0,
    created_by: str = "",
) -> dict | None:
    """Insert a Meraki organization (``provider`` "meraki"), a Cato account
    ("cato"), a Cisco FMC ("fmc"), a Palo Alto Panorama ("panorama"), an
    Appgate SDP collective ("appgate") or an OPNsense firewall ("opnsense").
    Returns ``None`` when the name is taken."""
    db = await _dbcore.get_db()
    try:
        try:
            cursor = await db.execute(
                """INSERT INTO meraki_orgs
                   (name, provider, org_id, base_url, api_key_enc, options_json,
                    auto_collect, collect_interval_seconds, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    name,
                    provider,
                    org_id,
                    base_url,
                    _encrypt_key(api_key),
                    json.dumps(options or {}),
                    1 if auto_collect else 0,
                    int(collect_interval_seconds),
                    created_by,
                ),
            )
        except Exception as exc:
            if _is_unique_violation(exc):
                return None
            raise
        await db.commit()
        new_id = cursor.lastrowid
    finally:
        await db.close()
    return await get_meraki_org(new_id)


async def get_meraki_org(org_ref: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"SELECT {_ORG_COLUMNS} FROM meraki_orgs WHERE id = ?", (org_ref,))
        return _org_row(await cursor.fetchone())
    finally:
        await db.close()


async def get_meraki_org_by_name(name: str) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"SELECT {_ORG_COLUMNS} FROM meraki_orgs WHERE name = ?", (name,))
        return _org_row(await cursor.fetchone())
    finally:
        await db.close()


async def get_device_source_candidates(provider: str, device_id: str, ip_address: str, org_id: str) -> list[dict]:
    """For a linked device, find its import source and any source pinned
    to its own appliance. Keep credential-free samples on their own link."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT h.id AS host_id, h.source_org_ref, s.id AS org_ref, s.org_id
               FROM hosts h
               JOIN meraki_orgs linked ON linked.id = h.source_org_ref AND linked.provider = h.source_provider
               JOIN meraki_orgs s ON s.provider = h.source_provider
                 AND (s.id = h.source_org_ref OR
                      (s.org_id = ? AND s.org_id <> '' AND s.api_key_enc <> '' AND linked.api_key_enc <> ''))
               WHERE h.source_provider = ? AND h.source_device_id = ? AND h.ip_address = ?""",
            (org_id, provider, device_id, ip_address),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_meraki_orgs() -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT {_ORG_COLUMNS},
                       (SELECT COUNT(*) FROM meraki_topology_snapshots s WHERE s.org_ref = meraki_orgs.id) AS snapshot_count
                FROM meraki_orgs ORDER BY name"""
        )
        return [org for org in (_org_row(r) for r in await cursor.fetchall()) if org]
    finally:
        await db.close()


class MerakiOrgChanged(Exception):
    """The source no longer matches the settings checked before an edit."""


_ACI_PUBLICATION = 0x41434950


async def aci_access_revisions() -> dict[int, int]:
    """Capture the access generation before reading any SLA windows."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT id, options_json FROM meraki_orgs WHERE provider = ?", ("cisco_aci",))
        return {
            row["id"]: json.loads(row["options_json"] or "{}").get("_access_revision", 0)
            for row in await cursor.fetchall()
        }
    finally:
        await db.close()


@asynccontextmanager
async def aci_monitoring_lock(refs: set[int], *, editing: bool = False) -> AsyncIterator[None]:
    """Fence publication against login edits and deletes across processes.

    The alerts, holds and SLA history commit separately. Keep a session
    lock on the same connection through those commits, then release it.
    Readers must recheck their observed revisions *after* taking the lock.
    """
    if not refs:
        yield
        return
    lock = "SELECT pg_advisory_lock(?, ?)" if editing else "SELECT pg_advisory_lock_shared(?, ?)"
    unlock = "SELECT pg_advisory_unlock(?, ?)" if editing else "SELECT pg_advisory_unlock_shared(?, ?)"
    db = await _dbcore.get_db()
    locked = []
    try:
        for ref in sorted(refs):
            await db.execute(lock, (_ACI_PUBLICATION, ref))
            locked.append(ref)
        yield
    finally:
        try:
            for ref in reversed(locked):
                await db.execute(unlock, (_ACI_PUBLICATION, ref))
        finally:
            await db.close()


async def _lock_org(db, org_ref: int) -> dict | None:
    """Lock the source in the caller's transaction until commit."""
    cursor = await db.execute(f"SELECT {_ORG_COLUMNS} FROM meraki_orgs WHERE id = ? FOR UPDATE", (org_ref,))
    return _org_row(await cursor.fetchone())


async def _lock_expected_org(db, org_ref: int, expected: dict) -> None:
    if await _lock_org(db, org_ref) != expected:
        raise MerakiOrgChanged


async def update_meraki_org(org_ref: int, *, expected: dict | None = None, **kwargs) -> dict | None:
    """Update the given fields. ``api_key`` is encrypted; ``options`` is
    JSON-encoded. A ``None`` value means "leave unchanged"; a negative
    ``status_interval_seconds`` stores NULL (the global interval). A changed
    ``base_url`` has not been read yet (``address_unread``). With ``expected``,
    only write if the checked source still matches under the row lock."""
    if kwargs.get("base_url") is not None:
        before = expected if expected is not None else await get_meraki_org(org_ref)
        if before and before.get("base_url") != kwargs["base_url"]:
            kwargs.update(address_unread=True, unreachable_since="")
    column_for = {
        "name": "name",
        "org_id": "org_id",
        "base_url": "base_url",
        "api_key": "api_key_enc",
        "options": "options_json",
        "last_build_at": "last_build_at",
        "last_build_status": "last_build_status",
        "last_build_message": "last_build_message",
        "auto_collect": "auto_collect",
        "collect_interval_seconds": "collect_interval_seconds",
        "status_interval_seconds": "status_interval_seconds",
        "unreachable_since": "unreachable_since",
        "address_unread": "address_unread",
    }
    sets: list[str] = []
    vals: list = []
    for key, value in kwargs.items():
        if key not in column_for or value is None:
            continue
        if key == "api_key":
            value = _encrypt_key(value)
        elif key == "options":
            value = json.dumps(value)
        elif key == "last_build_at":
            value = _stamp_param(value)
        elif key in ("auto_collect", "address_unread"):
            value = 1 if value else 0
        elif key == "collect_interval_seconds":
            value = int(value)
        elif key == "status_interval_seconds":
            # Negative: back to the global interval (NULL).
            value = int(value) if int(value) >= 0 else None
        sets.append(f"{column_for[key]} = ?")
        vals.append(value)
    if not sets:
        return await get_meraki_org(org_ref)
    sets.append("updated_at = NOW()")
    db = await _dbcore.get_db()
    try:
        sql, params = _safe_dynamic_update("meraki_orgs", sets, vals, "id = ?", org_ref)
        try:
            async with db.atomic():
                if expected is not None:
                    await _lock_expected_org(db, org_ref, expected)
                await db.execute(sql, params)
                if (
                    expected and expected["provider"] == "cisco_aci" and kwargs.get("options") is not None
                    and kwargs["options"].get("_access_revision", 0) != expected["options"].get("_access_revision", 0)
                ):
                    # The new account may see fewer devices. Invalidate the
                    # old projection atomically, including rows marked missing.
                    await db.execute("DELETE FROM aci_config_versions WHERE org_ref = ?", (org_ref,))
                    await _clear_aci_monitoring(db, org_ref)
        except Exception as exc:
            if _is_unique_violation(exc):
                return None
            raise
        await db.commit()
    finally:
        await db.close()
    return await get_meraki_org(org_ref)


async def _clear_aci_monitoring(db, org_ref: int) -> None:
    from routes.db.software import retire_aci_software

    # Also protects direct database callers. An edit through Sources already
    # owns this lock until it finishes closing the previous login's alerts.
    await db.execute("SELECT pg_advisory_xact_lock(?, ?)", (_ACI_PUBLICATION, org_ref))
    await retire_aci_software(db, org_ref)
    for table in (
        "topology_entity_state", "topology_availability_transitions", "topology_entity_values",
        "topology_entity_value_daily", "topology_sla_target_status", "topology_sla_target_status_history",
        "topology_rule_holds", "vendor_alerts", "vendor_alert_feeds",
    ):
        await db.execute(
            f"DELETE FROM {table} WHERE provider = ? AND org_ref = ?",  # nosec B608 - fixed tables above
            ("cisco_aci", org_ref),
        )


async def delete_meraki_org(org_ref: int) -> bool:
    db = await _dbcore.get_db()
    try:
        # Explicit child delete: SQLite only cascades with foreign_keys=ON.
        await db.execute("DELETE FROM meraki_topology_snapshots WHERE org_ref = ?", (org_ref,))
        await db.execute("DELETE FROM meraki_clients WHERE org_ref = ?", (org_ref,))
        await db.execute("DELETE FROM mac_known_addresses WHERE starts_with(place, ?)", (f"m:{org_ref}:",))
        # The last tunnel counter readings of the source (migration 0125).
        await db.execute("DELETE FROM topology_traffic_counters WHERE org_ref = ?", (org_ref,))
        # The security events of the source (migration 0126).
        await db.execute(
            "DELETE FROM security_events WHERE org_ref = ? AND provider = (SELECT provider FROM meraki_orgs WHERE id = ?)",
            (org_ref, org_ref),
        )
        cursor = await db.execute("DELETE FROM meraki_orgs WHERE id = ? RETURNING provider", (org_ref,))
        deleted = await cursor.fetchone()
        if deleted and deleted[0] == "cisco_aci":
            await _clear_aci_monitoring(db, org_ref)
        await db.commit()
        return deleted is not None
    finally:
        await db.close()


# What a collection says when a source has a key that this server cannot
# decrypt: the database came from an install with another netcontrol.key, or
# the app runs from source and in a container against one database, each
# with its own key file. The key is not lost, and "no API key" would send
# the user looking for a save that failed.
SOURCE_API_KEY_UNREADABLE = (
    "The stored API key cannot be decrypted: it was saved with a different encryption key "
    "(netcontrol.key) than this server has. Enter the API key again, or restore the original key file."
)


async def _stored_api_key(org_ref: int) -> str:
    """The API key of a source as stored (encrypted), "" when it has none."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT api_key_enc FROM meraki_orgs WHERE id = ?", (org_ref,))
        row = await cursor.fetchone()
    finally:
        await db.close()
    return str(row[0] or "") if row else ""


async def get_meraki_org_api_key(org_ref: int) -> str:
    """Decrypted Dashboard API key for collectors. Never returned by the API.

    "" when the source has no key and when its key cannot be decrypted;
    ``missing_source_api_key_reason`` tells the two apart for the user."""
    stored = await _stored_api_key(org_ref)
    if not stored:
        return ""
    from routes.crypto import decrypt

    try:
        return decrypt(stored) or ""
    except Exception:
        _LOGGER.warning("meraki: could not decrypt stored API key for org %s", org_ref)
        return ""


async def missing_source_api_key_reason(org_ref: int, none_stored: str) -> str:
    """Why ``get_meraki_org_api_key`` handed out nothing: ``none_stored``
    when the source has no key, ``SOURCE_API_KEY_UNREADABLE`` when it has
    one that this server cannot decrypt."""
    return SOURCE_API_KEY_UNREADABLE if await _stored_api_key(org_ref) else none_stored


async def latest_aci_config(org_ref: int) -> dict | None:
    """Private comparison input for a collection, including APIC page boundaries."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT config_json, observed_json, checked_at FROM aci_config_versions
               WHERE org_ref = ? ORDER BY id DESC LIMIT 1""", (org_ref,),
        )
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


async def _save_aci_config(db, org_ref: int, capture: Capture) -> None:
    """Under the locked source row, publish only against the version we compared."""
    cursor = await db.execute(
        "SELECT id, checked_at FROM aci_config_versions WHERE org_ref = ? ORDER BY id DESC LIMIT 1",
        (org_ref,),
    )
    latest = await cursor.fetchone()
    if (latest[1] if latest else None) != capture.previous_check:
        raise MerakiOrgChanged
    checked = capture.checked_at
    observed = json.dumps(capture.observed)
    if capture.body is None:
        await db.execute(
            "UPDATE aci_config_versions SET checked_at = ?, observed_json = ? WHERE id = ?",
            (checked, observed, latest[0]),
        )
        return
    await db.execute(
        """INSERT INTO aci_config_versions
           (org_ref, captured_at, checked_at, object_count, config_json, observed_json, audit_json)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (org_ref, checked, checked, capture.count, capture.body, observed, json.dumps(capture.audit)),
    )
    await db.execute(
        """DELETE FROM aci_config_versions WHERE id IN
           (SELECT id FROM aci_config_versions WHERE org_ref = ? ORDER BY id DESC OFFSET 50)""",
        (org_ref,),
    )


async def list_aci_config_versions(org_ref: int, query: str) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT id, captured_at, checked_at, object_count FROM aci_config_versions
               WHERE org_ref = ? AND (? = '' OR strpos(lower(config_json), lower(?)) > 0
                                     OR strpos(lower(audit_json), lower(?)) > 0)
               ORDER BY id DESC""",
            (org_ref, query, query, query),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def aci_config_range(org_ref: int, first: int, last: int) -> list[dict]:
    """Fetch both endpoints and just the audit evidence for intervening changes."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT id, CASE WHEN id IN (?, ?) THEN config_json END AS config_json, audit_json
               FROM aci_config_versions WHERE org_ref = ? AND id BETWEEN ? AND ? ORDER BY id""",
            (first, last, org_ref, first, last),
        )
        rows = rows_to_list(await cursor.fetchall())
        return rows if rows and rows[0]["id"] == first and rows[-1]["id"] == last else []
    finally:
        await db.close()


async def create_meraki_snapshot(
    org_ref: int,
    snapshot: dict,
    *,
    built_by: str = "",
    duration_seconds: float = 0.0,
    expected: dict | None = None,
    aci_config: Capture | None = None,
) -> int:
    summary = snapshot.get("summary") or {}
    warnings = len((snapshot.get("collection") or {}).get("errors") or [])
    db = await _dbcore.get_db()
    try:
        values = (
            org_ref, json.dumps(summary, separators=(",", ":")), json.dumps(snapshot, separators=(",", ":")),
            warnings, float(duration_seconds), built_by,
        )
        async with db.atomic():
            if expected is not None:
                await _lock_expected_org(db, org_ref, expected)
                if expected["provider"] == "cisco_aci" and aci_config is not None:
                    await _save_aci_config(db, org_ref, aci_config)
            cursor = await db.execute(
                """INSERT INTO meraki_topology_snapshots
                   (org_ref, summary_json, snapshot_json, warning_count, duration_seconds, built_by)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                values,
            )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def list_meraki_snapshots(org_ref: int | None = None, limit: int = 100) -> list[dict]:
    """Snapshot metadata, newest first. Never loads the snapshot body."""
    db = await _dbcore.get_db(read_only=True)
    try:
        where = "WHERE s.org_ref = ?" if org_ref is not None else ""
        params: tuple = (org_ref, limit) if org_ref is not None else (limit,)
        cursor = await db.execute(
            f"""SELECT {", ".join("s." + c.strip() for c in _SNAPSHOT_META_COLUMNS.split(","))}, o.name AS org_name
                FROM meraki_topology_snapshots s
                JOIN meraki_orgs o ON o.id = s.org_ref
                {where}
                ORDER BY s.id DESC LIMIT ?""",
            params,
        )
        return [_snapshot_meta(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_latest_meraki_snapshot_ids() -> list[tuple[int, int]]:
    """``(org_ref, snapshot_id)`` of the newest snapshot of every organization."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT org_ref, MAX(id) FROM meraki_topology_snapshots GROUP BY org_ref ORDER BY org_ref"
        )
        return [(int(row[0]), int(row[1])) for row in await cursor.fetchall()]
    finally:
        await db.close()


async def get_meraki_snapshot_ids_as_of(as_of: datetime) -> dict[int, int]:
    """``org_ref -> id`` of the newest snapshot of each source collected by
    ``as_of``; a source with none that old kept is left out."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT org_ref, MAX(id) FROM meraki_topology_snapshots WHERE created_at <= ? GROUP BY org_ref", (as_of,)
        )
        return {int(row[0]): int(row[1]) for row in await cursor.fetchall()}
    finally:
        await db.close()


async def get_meraki_snapshot(snapshot_id: int, *, include_body: bool = True) -> dict | None:
    columns = _SNAPSHOT_META_COLUMNS + (", snapshot_json" if include_body else "")
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"SELECT {columns} FROM meraki_topology_snapshots WHERE id = ?", (snapshot_id,))
        row = row_to_dict(await cursor.fetchone())
    finally:
        await db.close()
    if row is None:
        return None
    row = _snapshot_meta(row)
    if include_body:
        try:
            row["snapshot"] = json.loads(row.pop("snapshot_json", None) or "{}")
        except TypeError, ValueError:
            row["snapshot"] = {}
    return row


async def delete_meraki_snapshot(snapshot_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM meraki_topology_snapshots WHERE id = ?", (snapshot_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def prune_meraki_snapshots(org_ref: int, keep: int) -> int:
    """Delete all but the newest ``keep`` snapshots of an organization."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT id FROM meraki_topology_snapshots WHERE org_ref = ? ORDER BY id DESC",
            (org_ref,),
        )
        stale = [row[0] for row in await cursor.fetchall()][max(1, int(keep)) :]
        for snapshot_id in stale:
            await db.execute("DELETE FROM meraki_topology_snapshots WHERE id = ?", (snapshot_id,))
        if stale:
            await db.commit()
        return len(stale)
    finally:
        await db.close()


# ── Clients (MAC tracking) ───────────────────────────────────────────────────

_CLIENT_FIELDS = (
    "network_id",
    "network_name",
    "mac_address",
    "ip_address",
    "ip6_address",
    "vlan",
    "device_serial",
    "device_name",
    "port_name",
    "description",
    "manufacturer",
    "ssid",
    "status",
    "first_seen",
    "last_seen",
)


async def upsert_meraki_clients(org_ref: int, clients: list[dict]) -> int:
    """Record the clients of one collection in a single transaction.

    One row per (organization, network, MAC): a client seen again has its
    location and ``last_seen`` refreshed while ``first_seen`` is kept, and a
    client missing from this collection is left as it was. A new address
    (``ip_address``, ``ip6_address``) or description replaces the stored
    one; an empty one keeps it. ``signal_dbm`` is the reading of this
    collection: none (``None``) clears the stored one, so it is never stale.
    So is ``onboarding_failures`` (a dict, stored as JSON; ``None`` is
    unknown, which zero counts are not).
    """
    if not clients:
        return 0
    columns = ", ".join(_CLIENT_FIELDS)
    marks = ", ".join("?" for _ in _CLIENT_FIELDS)
    refreshed = ("network_name", "vlan", "device_serial", "device_name", "port_name", "manufacturer", "ssid", "status")
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            f"""INSERT INTO meraki_clients (org_ref, {columns}, signal_dbm, onboarding_failures)
                VALUES (?, {marks}, ?, ?)
                ON CONFLICT(org_ref, network_id, mac_address) DO UPDATE SET
                 {", ".join(f"{c} = excluded.{c}" for c in refreshed)},
                 signal_dbm = excluded.signal_dbm,
                 onboarding_failures = excluded.onboarding_failures,
                 ip_address = CASE
                     WHEN excluded.ip_address <> '' THEN excluded.ip_address
                     ELSE meraki_clients.ip_address
                 END,
                 ip6_address = CASE
                     WHEN excluded.ip6_address <> '' THEN excluded.ip6_address
                     ELSE meraki_clients.ip6_address
                 END,
                 description = CASE
                     WHEN excluded.description <> '' THEN excluded.description
                     ELSE meraki_clients.description
                 END,
                 last_seen = CASE
                     WHEN excluded.last_seen > meraki_clients.last_seen THEN excluded.last_seen
                     ELSE meraki_clients.last_seen
                 END""",
            [
                (
                    org_ref,
                    *(client[f] for f in _CLIENT_FIELDS),
                    client.get("signal_dbm"),
                    None if (failed := client.get("onboarding_failures")) is None else json.dumps(failed),
                )
                for client in clients
            ],
        )
        networks: dict[str, list[tuple[str, int]]] = {}
        for client in clients:
            networks.setdefault(str(client["network_id"]), []).append((client["mac_address"], client["vlan"]))
        for network_id, sightings in sorted(networks.items()):
            await note_known_addresses(db, f"m:{org_ref}:{network_id}", None, sightings)
        await db.commit()
        return len(clients)
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def search_meraki_clients(query: str, limit: int = 100, *, wireless_only: bool = False) -> list[dict]:
    """Clients matching a MAC (any format), IP, IPv6 address (any spelling
    of a whole one: ``ip6_address`` is canonical text), port, client name or
    device name. A blank query returns the most recently seen clients.
    ``wireless_only``: only clients on an SSID."""
    raw = query.strip()
    where = ""
    params: list = []
    if raw:
        pattern = f"%{raw.lower()}%"
        normalized = raw.lower().replace(":", "").replace("-", "").replace(".", "").replace(" ", "")
        hex_only = bool(normalized) and all(c in "0123456789abcdef" for c in normalized)
        if hex_only and len(normalized) >= 6:
            mac_clause, mac_pattern = "REPLACE(c.mac_address, ':', '') LIKE ?", f"%{normalized}%"
        else:
            mac_clause, mac_pattern = "c.mac_address LIKE ?", pattern
        try:
            ip6_pattern = f"%{ipaddress.IPv6Address(raw)}%"
        except ValueError:
            ip6_pattern = pattern
        where = f"""WHERE {mac_clause}
                       OR c.ip_address LIKE ?
                       OR c.ip6_address LIKE ?
                       OR LOWER(c.port_name) LIKE ?
                       OR LOWER(c.description) LIKE ?
                       OR LOWER(c.device_name) LIKE ?"""
        where = "WHERE (" + where[len("WHERE ") :] + ")"
        params = [mac_pattern, pattern, ip6_pattern, pattern, pattern, pattern]
    if wireless_only:
        where = (where + " AND " if where else "WHERE ") + "c.ssid <> ''"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT c.*, o.name AS org_name
                FROM meraki_clients c
                JOIN meraki_orgs o ON o.id = c.org_ref
                {where}
                ORDER BY c.last_seen DESC, c.id DESC LIMIT ?""",
            (*params, limit),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_described_meraki_clients(networks: list[tuple[int, str]]) -> list[dict]:
    """The clients with a description (the name the client reports) in the
    given (organization, network ID) pairs, newest first."""
    if not networks:
        return []
    db = await _dbcore.get_db(read_only=True)
    try:
        found: list[dict] = []
        for org_ref, network_id in dict.fromkeys(networks):
            cursor = await db.execute(
                """SELECT * FROM meraki_clients
                    WHERE org_ref = ? AND network_id = ? AND description <> ''
                    ORDER BY last_seen DESC, id DESC""",
                (org_ref, network_id),
            )
            # first_seen / last_seen are TEXT, handed out as stored.
            found.extend(rows_to_list(await cursor.fetchall()))
        return found
    finally:
        await db.close()


async def get_meraki_client_stats() -> dict:
    """Counts for the MAC tracking header. ``unique_macs`` spans both the
    Meraki clients and the inventory hosts' forwarding tables."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT COUNT(*), COUNT(DISTINCT device_serial), MAX(last_seen) FROM meraki_clients")
        row = await cursor.fetchone()
        entries = int(row[0] or 0) if row else 0
        stats = {
            "entries": entries,
            "devices": int(row[1] or 0) if row else 0,
            "last_seen": row[2] if row else None,
            "unique_macs": 0,
        }
        if entries:
            cursor = await db.execute(
                """SELECT COUNT(*) FROM (
                       SELECT mac_address FROM mac_address_table
                       UNION
                       SELECT mac_address FROM meraki_clients
                   ) AS tracked"""
            )
            row = await cursor.fetchone()
            stats["unique_macs"] = int(row[0] or 0) if row else 0
        return stats
    finally:
        await db.close()


# auth_settings key: ``{"before": <UTC time>}``, the latest time up to which a
# cleanup removed clients. What was seen before it is no longer known
# (``routes.db.ipam.seen_days_kept``).
CLIENTS_REMOVED_BEFORE = "meraki_clients_removed_before"


async def cleanup_stale_meraki_clients(days: int = 30) -> int:
    """Remove clients not seen in the given number of days, and record up to
    when in the same transaction."""
    cutoff = (datetime.now(UTC) - timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M:%S")
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM meraki_clients WHERE last_seen < ?", (cutoff,))
        removed = cursor.rowcount or 0
        if removed > 0:
            # One fixed form, so the texts sort by time: a later cleanup that
            # keeps more days does not bring the removed clients back.
            await db.execute(
                """INSERT INTO auth_settings (key, value, updated_at) VALUES (?, ?, datetime('now'))
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')
                   WHERE excluded.value > auth_settings.value""",
                (CLIENTS_REMOVED_BEFORE, json.dumps({"before": cutoff})),
            )
        await db.commit()
        return removed
    finally:
        await db.close()
