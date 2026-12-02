"""Certificate inventory: storage only (the rules are
``netcontrol.cert_inventory``, the scheduler, alerts and API
``netcontrol.routes.tls_certificates``).

Tables (migration 0164):

- ``tls_certificates``: one row per certificate. A checked one
  (``source`` ``scan``) is the current certificate on one port of an
  inventory host (``scan_key`` ``<host_id>:<port>``, unique), with its parsed
  fields, its chain as JSON, when it was first and last seen and which of
  its alerts are open (``alert_state``); ``status`` ``missing`` once the
  port stopped serving one. A manual one (``source`` ``manual``) is an
  entry for a certificate no check reaches: a name, an expiry, where it
  lives, notes, optionally an inventory host. Both go with their host
  (``ON DELETE CASCADE``).
- ``tls_certificate_changes``: when a checked certificate was replaced
  (old and new fingerprint, end date and issuer), at most
  ``HISTORY_PER_CERTIFICATE`` per certificate, and none older than the
  retention (``purge_tls_certificates``).
- ``tls_cert_scan_overrides``: the per inventory group and per host
  opt-out and extra ports (one row per group or host).
- ``tls_cert_scan_state``: per host, when it is next due, when it was last
  checked and what came of it, and the claim of the process checking it.
"""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "claim_due_cert_scans",
    "create_manual_certificate",
    "delete_scanned_certificates_except",
    "delete_tls_certificate",
    "ensure_cert_scan_state",
    "finish_cert_scan",
    "get_cert_scan_state",
    "get_tls_certificate",
    "list_cert_scan_overrides",
    "list_tls_certificate_changes",
    "list_tls_certificates",
    "mark_certificate_missing",
    "purge_tls_certificates",
    "set_cert_scan_override",
    "set_tls_certificate_alert_state",
    "update_manual_certificate",
    "upsert_scanned_certificate",
]

HISTORY_PER_CERTIFICATE = 10
# A checked certificate no longer served is kept this long after it was last seen.
MISSING_KEEP_DAYS = 30

# The parsed fields a check writes (``cert_inventory.certificate_record``).
_RECORD_COLUMNS = (
    "subject",
    "common_name",
    "issuer",
    "issuer_common_name",
    "sans",
    "serial",
    "signature_algorithm",
    "signature_hash",
    "key_type",
    "key_bits",
    "not_before",
    "not_after",
    "fingerprint_sha256",
    "chain",
    "trusted",
    "self_signed",
    "name_matches",
)
_MANUAL_COLUMNS = ("name", "host_id", "not_after", "location", "notes", "common_name", "issuer")
_JSON_COLUMNS = {"sans": [], "chain": [], "alert_state": {}}
_TRI_COLUMNS = ("trusted", "name_matches")

_SELECT = """
    SELECT c.*, h.hostname AS hostname, h.ip_address AS ip_address, h.group_id AS group_id
    FROM tls_certificates c LEFT JOIN hosts h ON h.id = c.host_id
"""


def _loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _row(row: dict) -> dict:
    for column, default in _JSON_COLUMNS.items():
        if column in row:
            row[column] = _loads(row[column], default)
    for column in _TRI_COLUMNS:
        if column in row:
            row[column] = None if row[column] is None else bool(row[column])
    row["self_signed"] = bool(row.get("self_signed"))
    return row


def _tri(value: Any) -> int | None:
    return None if value is None else (1 if value else 0)


def _record_values(record: dict) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for column in _RECORD_COLUMNS:
        value = record.get(column)
        if column in ("sans", "chain"):
            value = json.dumps(value or [])
        elif column in _TRI_COLUMNS:
            value = _tri(value)
        elif column == "self_signed":
            value = 1 if value else 0
        elif value is None and column not in ("key_bits", "not_before", "not_after"):
            value = ""
        out[column] = value
    return out


def scan_key(host_id: int, port: int) -> str:
    return f"{int(host_id)}:{int(port)}"


# ── Reads ────────────────────────────────────────────────────────────────────


async def list_tls_certificates(host_id: int | None = None) -> list[dict]:
    """Every certificate (checked and manual) with its host's name, address
    and group; ``host_id`` keeps one host's. Soonest end first."""
    where, params = "", ()
    if host_id is not None:
        where, params = " WHERE c.host_id = ?", (int(host_id),)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            _SELECT + where + " ORDER BY c.not_after NULLS LAST, c.id",  # nosec B608 - fixed clauses
            params,
        )
        return [_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_tls_certificate(cert_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_SELECT + " WHERE c.id = ?", (int(cert_id),))
        row = await cursor.fetchone()
        return _row(dict(row)) if row else None
    finally:
        await db.close()


async def list_tls_certificate_changes(cert_id: int) -> list[dict]:
    """The replacements of a checked certificate, newest first."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT id, changed_at, old_fingerprint, new_fingerprint, old_not_after, new_not_after,
                      old_issuer, new_issuer
               FROM tls_certificate_changes WHERE certificate_id = ?
               ORDER BY changed_at DESC, id DESC""",
            (int(cert_id),),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


# ── Checked certificates ─────────────────────────────────────────────────────


async def upsert_scanned_certificate(
    host_id: int, port: int, record: dict, checked_at: datetime
) -> tuple[int, dict | None]:
    """Store the certificate read on ``port`` of ``host_id``: a new row, or
    the row of that port updated (seen now, status ``ok``). Returns its id
    and, when the fingerprint differs from the stored one, the stored row
    before (the replacement is kept in ``tls_certificate_changes``, at most
    ``HISTORY_PER_CERTIFICATE`` per certificate). One transaction."""
    key = scan_key(host_id, port)
    values = _record_values(record)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT id, fingerprint_sha256, not_after, issuer FROM tls_certificates WHERE scan_key = ?", (key,)
        )
        found = await cursor.fetchone()
        old = dict(found) if found else None
        if old is None:
            columns = ["source", "scan_key", "host_id", "port", "status", "detail", *values]
            params = ["scan", key, int(host_id), int(port), "ok", "", *values.values()]
            columns += ["first_seen_at", "last_seen_at", "last_checked_at"]
            params += [checked_at, checked_at, checked_at]
            marks = ", ".join("?" for _ in columns)
            cursor = await db.execute(
                f"INSERT INTO tls_certificates ({', '.join(columns)}) VALUES ({marks}) RETURNING id",  # nosec B608 - fixed column names
                tuple(params),
            )
            cert_id = int(cursor.lastrowid)
            await db.commit()
            return cert_id, None
        cert_id = int(old["id"])
        changed = bool(old.get("fingerprint_sha256")) and old["fingerprint_sha256"] != values["fingerprint_sha256"]
        sets = [f"{column} = ?" for column in values]
        params = list(values.values())
        sets += ["status = 'ok'", "detail = ''", "last_seen_at = ?", "last_checked_at = ?", "updated_at = NOW()"]
        params += [checked_at, checked_at]
        if changed:
            sets.append("changed_at = ?")
            params.append(checked_at)
        await db.execute(
            f"UPDATE tls_certificates SET {', '.join(sets)} WHERE id = ?",  # nosec B608 - fixed column names
            (*params, cert_id),
        )
        if changed:
            await db.execute(
                """INSERT INTO tls_certificate_changes
                       (certificate_id, changed_at, old_fingerprint, new_fingerprint,
                        old_not_after, new_not_after, old_issuer, new_issuer)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    cert_id,
                    checked_at,
                    old["fingerprint_sha256"],
                    values["fingerprint_sha256"],
                    old.get("not_after"),
                    values["not_after"],
                    old.get("issuer") or "",
                    values["issuer"],
                ),
            )
            await db.execute(
                """DELETE FROM tls_certificate_changes
                   WHERE certificate_id = ? AND id NOT IN (
                       SELECT id FROM tls_certificate_changes WHERE certificate_id = ?
                       ORDER BY changed_at DESC, id DESC LIMIT ?)""",
                (cert_id, cert_id, HISTORY_PER_CERTIFICATE),
            )
        await db.commit()
        return cert_id, (old if changed else None)
    finally:
        await db.close()


async def mark_certificate_missing(host_id: int, port: int, detail: str, checked_at: datetime) -> int | None:
    """The port that served a certificate answered with none: status
    ``missing`` (its fields stay, ``last_seen_at`` too). Returns its id, or
    None when no certificate was stored for the port."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE tls_certificates SET status = 'missing', detail = ?, last_checked_at = ?, updated_at = NOW()
               WHERE scan_key = ? RETURNING id""",
            (detail[:200], checked_at, scan_key(host_id, port)),
        )
        row = await cursor.fetchone()
        await db.commit()
        return int(row[0]) if row else None
    finally:
        await db.close()


async def delete_scanned_certificates_except(host_id: int, ports: list[int]) -> list[dict]:
    """Delete the checked certificates of ``host_id`` on ports no longer
    checked (all of them for an empty list: the host opted out or is not
    contacted). Returns the deleted rows (``id``, ``alert_state``), for
    their alerts to be resolved."""
    keep = [int(p) for p in ports]
    where = "source = 'scan' AND host_id = ?"
    params: list[Any] = [int(host_id)]
    if keep:
        where += f" AND port NOT IN ({', '.join('?' for _ in keep)})"
        params += keep
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"DELETE FROM tls_certificates WHERE {where} RETURNING id, alert_state",  # nosec B608 - placeholders only
            tuple(params),
        )
        rows = [_row(r) for r in rows_to_list(await cursor.fetchall())]
        await db.commit()
        return rows
    finally:
        await db.close()


async def set_tls_certificate_alert_state(cert_id: int, alert_state: dict) -> None:
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE tls_certificates SET alert_state = ? WHERE id = ?", (json.dumps(alert_state), int(cert_id))
        )
        await db.commit()
    finally:
        await db.close()


# ── Manual entries ───────────────────────────────────────────────────────────


def _manual_values(fields: dict) -> dict[str, Any]:
    return {k: fields.get(k) if k in ("host_id", "not_after") else str(fields.get(k) or "") for k in _MANUAL_COLUMNS}


async def create_manual_certificate(fields: dict, created_by: str = "") -> int:
    values = _manual_values(fields)
    columns = ["source", "status", *values, "created_by"]
    params = ["manual", "manual", *values.values(), created_by]
    marks = ", ".join("?" for _ in columns)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"INSERT INTO tls_certificates ({', '.join(columns)}) VALUES ({marks}) RETURNING id",  # nosec B608 - fixed column names
            tuple(params),
        )
        await db.commit()
        return int(cursor.lastrowid)
    finally:
        await db.close()


async def update_manual_certificate(cert_id: int, fields: dict) -> None:
    values = _manual_values(fields)
    sets = [f"{column} = ?" for column in values] + ["updated_at = NOW()"]
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"UPDATE tls_certificates SET {', '.join(sets)} WHERE id = ? AND source = 'manual'",  # nosec B608 - fixed column names
            (*values.values(), int(cert_id)),
        )
        await db.commit()
    finally:
        await db.close()


async def delete_tls_certificate(cert_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM tls_certificates WHERE id = ?", (int(cert_id),))
        await db.commit()
        return (cursor.rowcount or 0) > 0
    finally:
        await db.close()


# ── Overrides ────────────────────────────────────────────────────────────────


async def list_cert_scan_overrides() -> list[dict]:
    """Every override with its host's or group's name; ``ports`` a list,
    ``enabled`` true, false or None."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT o.id, o.host_id, o.group_id, o.enabled, o.ports, o.updated_by, o.updated_at,
                      h.hostname AS hostname, h.group_id AS host_group_id, g.name AS group_name
               FROM tls_cert_scan_overrides o
               LEFT JOIN hosts h ON h.id = o.host_id
               LEFT JOIN inventory_groups g ON g.id = o.group_id
               ORDER BY o.group_id NULLS LAST, g.name, h.hostname, o.id"""
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for row in rows:
        row["ports"] = _loads(row.get("ports"), [])
        row["enabled"] = None if row.get("enabled") is None else bool(row["enabled"])
    return rows


async def set_cert_scan_override(
    *, host_id: int | None = None, group_id: int | None = None, enabled: bool | None, ports: list[int], user: str = ""
) -> None:
    """Write the override of one host or one group (exactly one of the
    two); an override that changes nothing (``enabled`` None, no ports) is
    deleted."""
    if (host_id is None) == (group_id is None):
        raise ValueError("one of host_id and group_id")
    column, ref = ("host_id", int(host_id)) if host_id is not None else ("group_id", int(group_id or 0))
    db = await _dbcore.get_db()
    try:
        await db.execute(f"DELETE FROM tls_cert_scan_overrides WHERE {column} = ?", (ref,))  # nosec B608 - fixed column
        if enabled is not None or ports:
            await db.execute(
                f"INSERT INTO tls_cert_scan_overrides ({column}, enabled, ports, updated_by) VALUES (?, ?, ?, ?)",  # nosec B608 - fixed column
                (ref, _tri(enabled), json.dumps(sorted(set(ports))), user),
            )
        await db.commit()
    finally:
        await db.close()


# ── Schedule ─────────────────────────────────────────────────────────────────


async def ensure_cert_scan_state(interval_seconds: int, now: datetime) -> int:
    """Give every inventory host without one a schedule row, first due at a
    random time within one interval from ``now`` (hosts added together do
    not all go at once). Returns how many were added."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("SELECT id FROM hosts WHERE id NOT IN (SELECT host_id FROM tls_cert_scan_state)")
        missing = [int(r[0]) for r in await cursor.fetchall()]
        for host_id in missing:
            due = now + timedelta(seconds=random.uniform(0, max(1, int(interval_seconds))))  # nosec B311 - spreading, not security
            await db.execute(
                "INSERT INTO tls_cert_scan_state (host_id, next_scan_at) VALUES (?, ?) ON CONFLICT (host_id) DO NOTHING",
                (host_id, due),
            )
        await db.commit()
        return len(missing)
    finally:
        await db.close()


async def claim_due_cert_scans(now: datetime, stale_after_seconds: int, limit: int) -> list[int]:
    """Claim the hosts that are due and not claimed by a check still going
    (a claim older than ``stale_after_seconds`` is taken over), longest
    waiting first: one statement, so two app processes never check the same
    host. Returns their ids."""
    stale = now - timedelta(seconds=max(1, int(stale_after_seconds)))
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE tls_cert_scan_state SET claimed_at = ?
               WHERE host_id IN (
                   SELECT host_id FROM tls_cert_scan_state
                   WHERE next_scan_at <= ? AND (claimed_at IS NULL OR claimed_at < ?)
                   ORDER BY next_scan_at, host_id
                   LIMIT ?
                   FOR UPDATE SKIP LOCKED)
               RETURNING host_id""",
            (now, now, stale, int(limit)),
        )
        ids = [int(r[0]) for r in await cursor.fetchall()]
        await db.commit()
        return ids
    finally:
        await db.close()


async def finish_cert_scan(host_id: int, checked_at: datetime, next_at: datetime, result: str) -> None:
    """Record a host's check (or why it was skipped), set when it is next
    due and release the claim."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """INSERT INTO tls_cert_scan_state (host_id, next_scan_at, last_scan_at, last_result, claimed_at)
               VALUES (?, ?, ?, ?, NULL)
               ON CONFLICT (host_id) DO UPDATE SET next_scan_at = excluded.next_scan_at,
                   last_scan_at = excluded.last_scan_at, last_result = excluded.last_result, claimed_at = NULL""",
            (int(host_id), next_at, checked_at, result[:200]),
        )
        await db.commit()
    finally:
        await db.close()


async def get_cert_scan_state(host_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT host_id, next_scan_at, last_scan_at, last_result FROM tls_cert_scan_state WHERE host_id = ?",
            (int(host_id),),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


# ── Retention ────────────────────────────────────────────────────────────────


async def purge_tls_certificates(history_days: int, missing_days: int = MISSING_KEEP_DAYS) -> int:
    """Delete the change history older than ``history_days`` and the checked
    certificates not served for ``missing_days`` (``missing`` and last seen
    before then). Returns how many rows went."""
    now = datetime.now(UTC)
    history_cutoff = now - timedelta(days=max(1, int(history_days)))
    missing_cutoff = now - timedelta(days=max(1, int(missing_days)))
    removed = await _dbcore.chunked_delete("tls_certificate_changes", "changed_at < ?", (history_cutoff,))
    removed += await _dbcore.chunked_delete(
        "tls_certificates", "source = 'scan' AND status = 'missing' AND last_seen_at < ?", (missing_cutoff,)
    )
    return removed
