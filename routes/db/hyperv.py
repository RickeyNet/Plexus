"""Hyper-V reports of Windows server agents and what binds records to them
(migration 0279): the latest report of each enrolled agent, the machines each
server listed, and the cluster and virtual machine record of each Hyper-V
identity.

Used by ``netcontrol.routes.server_agents`` (a report is taken whole with the
machines it lists, in one transaction that rechecks the agent's credential)
and ``netcontrol.routes.hyperv_virtualization`` (the sync). Imported as a
module, like ``routes.db.server_agents``: nothing here is on the
``routes.database`` facade.

A report waits for the sync until ``synced_at`` reaches its ``received_at``,
so a report that arrived before a restart is still synced after it.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from routes.database import row_to_dict, rows_to_list
from routes.db.path_tests import utc_text
from routes.db.server_agents import connection

_REPORT = """SELECT r.host_id, r.received_at, r.complete_at, r.report_json, r.sync_json, r.cluster_uid, r.cluster_id
             FROM hyperv_reports r"""
_INTERVAL = "make_interval(secs => CAST(? AS DOUBLE PRECISION))"


def _text(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def _report(row) -> dict | None:
    """A stored report: ``report`` (as accepted) and ``sync`` (the counts of
    the last sync, or ``None``) decoded; ``received_at`` as stored, for
    ``mark_synced``."""
    result = row_to_dict(row)
    if result is None:
        return None
    result["report"] = json.loads(result.pop("report_json"))
    sync = result.pop("sync_json")
    result["sync"] = json.loads(sync) if sync else None
    return result


async def ingest(
    digest: str, report: dict[str, Any], uids: Iterable[str] | None, complete: bool, min_seconds: int
) -> int | None:
    """Store the report of the agent with the credential ``digest`` and the
    machines it lists; the host id, or ``None`` when the credential is not an
    enrolled agent's or the agent's last report is younger than
    ``min_seconds``.

    The insert reads the host from the credential under the write lock, so a
    report cannot outlive a revocation or name another host. ``uids``
    (``None``: the list of machines was not read) refresh what the server
    lists; only a ``complete`` list removes the machines it does not name.
    """
    async with connection() as db:
        cursor = await db.execute(
            f"""INSERT INTO hyperv_reports (host_id, report_json, received_at)
               SELECT host_id, CAST(? AS TEXT), NOW() FROM server_agents WHERE token_hash = ?
               ON CONFLICT (host_id) DO UPDATE
                 SET report_json = excluded.report_json, received_at = excluded.received_at
                 WHERE hyperv_reports.received_at <= NOW() - {_INTERVAL}
               RETURNING host_id""",  # nosec B608 - a constant fragment
            (_text(report), digest, min_seconds),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        host_id = int(row["host_id"])
        if uids is not None:
            if complete:
                await db.execute("UPDATE hyperv_reports SET complete_at = NOW() WHERE host_id = ?", (host_id,))
                await db.execute("DELETE FROM hyperv_sightings WHERE host_id = ?", (host_id,))
            listed = [(host_id, uid) for uid in uids]
            if listed:
                await db.executemany(
                    """INSERT INTO hyperv_sightings (host_id, vm_uid, seen_at) VALUES (?, ?, NOW())
                       ON CONFLICT (host_id, vm_uid) DO UPDATE SET seen_at = excluded.seen_at""",
                    listed,
                )
        await db.commit()
        return host_id


async def get_report(host_id: int) -> dict | None:
    async with connection(read_only=True) as db:
        cursor = await db.execute(_REPORT + " WHERE r.host_id = ?", (int(host_id),))
        return _report(await cursor.fetchone())


async def pending() -> list[int]:
    """The hosts whose latest report the sync has not used yet, oldest
    report first."""
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            """SELECT host_id FROM hyperv_reports
               WHERE synced_at IS NULL OR synced_at < received_at ORDER BY received_at, host_id"""
        )
        return [int(row["host_id"]) for row in await cursor.fetchall()]


async def mark_synced(host_id: int, received_at: str, summary: dict[str, int]) -> bool:
    """Claim this exact report for measurement when its sync succeeds.

    Only one collector can advance synced_at. A replacement report that
    arrived during the sync keeps waiting for its own pass.
    """
    async with connection() as db:
        cursor = await db.execute(
            """UPDATE hyperv_reports SET sync_json = ?, synced_at = received_at
               WHERE host_id = ? AND received_at = CAST(CAST(? AS TEXT) AS TIMESTAMPTZ)
                 AND (synced_at IS NULL OR synced_at < received_at)""",
            (_text(summary), int(host_id), received_at),
        )
        await db.commit()
        return cursor.rowcount == 1


async def summary(host_id: int) -> dict | None:
    """``received_at`` and ``synced_at`` (UTC text), ``report`` and ``sync``
    of the host's latest report, for the agent's detail."""
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            "SELECT received_at, synced_at, report_json, sync_json FROM hyperv_reports WHERE host_id = ?",
            (int(host_id),),
        )
        row = _report(await cursor.fetchone())
    if row is None:
        return None
    return {**row, "received_at": utc_text(row["received_at"]), "synced_at": utc_text(row["synced_at"])}


async def domain_reports() -> list[dict]:
    """Every stored report with what monitoring needs beside it: the
    inventory host (``hostname``, ``ip_address``), how long ago the report
    came (``age_seconds``) and the original receipt time (``received_epoch``,
    both by the database's clock, so a restart or a clock
    step of the application changes nothing), where the sync placed the
    server (``cluster_uid``, ``cluster_id``, ``cluster_name``: the record's
    name) and the agent's latest health and posture reports with the age of
    its last check-in (``health``, ``posture``, ``health_age_seconds``;
    ``None`` when it sent none). Ordered by host."""
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            """SELECT r.host_id, r.received_at, r.report_json, r.cluster_uid, r.cluster_id,
                      EXTRACT(EPOCH FROM r.received_at) AS received_epoch,
                      EXTRACT(EPOCH FROM (NOW() - r.received_at)) AS age_seconds,
                      h.hostname, h.ip_address, c.name AS cluster_name,
                      a.health_json, a.posture_json,
                      EXTRACT(EPOCH FROM (NOW() - a.last_seen_at)) AS health_age_seconds
               FROM hyperv_reports r
               JOIN hosts h ON h.id = r.host_id
               JOIN server_agents a ON a.host_id = r.host_id
               LEFT JOIN clusters c ON c.id = r.cluster_id
               ORDER BY r.host_id"""
        )
        rows = rows_to_list(await cursor.fetchall())
    for row in rows:
        row["report"] = json.loads(row.pop("report_json"))
        for column in ("health_json", "posture_json"):
            value = row.pop(column)
            row[column.removesuffix("_json")] = json.loads(value) if value else None
        for column in ("received_epoch", "age_seconds", "health_age_seconds"):
            row[column] = float(row[column]) if row[column] is not None else None
    return rows


async def held_machines() -> list[dict]:
    """Every bound machine: its Hyper-V identity (``vm_uid``), the server
    that holds it (``holder_id``; ``None``: that server was deleted), how
    many complete reads of that server in a row did not list it
    (``misses``) and the ``name`` of its virtual machine record. Ordered by
    identity."""
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            """SELECT m.vm_uid, m.host_id AS holder_id, m.misses, v.name
               FROM hyperv_machines m JOIN virtual_machines v ON v.id = m.vm_id ORDER BY m.vm_uid"""
        )
        return rows_to_list(await cursor.fetchall())


# ── Clusters ─────────────────────────────────────────────────────────────────


async def get_cluster_id(cluster_uid: str) -> int | None:
    async with connection(read_only=True) as db:
        cursor = await db.execute("SELECT cluster_id FROM hyperv_clusters WHERE cluster_uid = ?", (cluster_uid,))
        row = await cursor.fetchone()
        return int(row["cluster_id"]) if row else None


async def bind_cluster(cluster_uid: str, cluster_id: int) -> None:
    async with connection() as db:
        await db.execute(
            """INSERT INTO hyperv_clusters (cluster_uid, cluster_id) VALUES (?, ?)
               ON CONFLICT (cluster_uid) DO UPDATE SET cluster_id = excluded.cluster_id""",
            (cluster_uid, int(cluster_id)),
        )
        await db.commit()


async def placed_reports(cluster_uid: str, except_host: int) -> list[dict]:
    """The stored reports of the other servers the sync placed in the
    cluster record ``cluster_uid``."""
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            _REPORT + " WHERE r.cluster_uid = ? AND r.cluster_id IS NOT NULL AND r.host_id <> ? ORDER BY r.host_id",
            (cluster_uid, int(except_host)),
        )
        return [report for row in await cursor.fetchall() if (report := _report(row)) is not None]


async def set_placement(host_id: int, cluster_uid: str, cluster_id: int) -> None:
    async with connection() as db:
        await db.execute(
            "UPDATE hyperv_reports SET cluster_uid = ?, cluster_id = ? WHERE host_id = ?",
            (cluster_uid, int(cluster_id), int(host_id)),
        )
        await db.commit()


# ── Virtual machines ─────────────────────────────────────────────────────────

_BINDING = """SELECT m.vm_uid, m.host_id AS holder_id, m.misses, v.*
              FROM hyperv_machines m JOIN virtual_machines v ON v.id = m.vm_id"""


async def bindings(host_id: int, uids: Iterable[str]) -> dict[str, dict]:
    """By Hyper-V identity, the virtual machine record (a row of
    ``virtual_machines``, with ``holder_id``: the server that holds it, and
    ``misses``) of every identity in ``uids`` and of every machine the
    server ``host_id`` holds."""
    wanted = sorted(set(uids))
    clause, params = "m.host_id = ?", [int(host_id)]
    if wanted:
        clause += f" OR m.vm_uid IN ({', '.join('?' * len(wanted))})"
        params += wanted
    async with connection(read_only=True) as db:
        cursor = await db.execute(f"{_BINDING} WHERE {clause} ORDER BY m.vm_uid", tuple(params))  # nosec B608 - placeholders only
        return {str(row["vm_uid"]): row for row in rows_to_list(await cursor.fetchall())}


async def unreported() -> list[dict]:
    """The bound machines no reporting server holds: their server was
    deleted or its agent is no longer enrolled. Rows as ``bindings`` gives."""
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            f"""{_BINDING} WHERE m.host_id IS NULL
                   OR NOT EXISTS (SELECT 1 FROM hyperv_reports r WHERE r.host_id = m.host_id)
                ORDER BY m.vm_uid"""  # nosec B608 - a constant fragment
        )
        return rows_to_list(await cursor.fetchall())


async def bind_machine(vm_uid: str, vm_id: int, host_id: int) -> None:
    """Bind the identity to its record, held by the server ``host_id``."""
    async with connection() as db:
        await db.execute(
            """INSERT INTO hyperv_machines (vm_uid, vm_id, host_id, misses) VALUES (?, ?, ?, 0)
               ON CONFLICT (vm_uid) DO UPDATE SET vm_id = excluded.vm_id, host_id = excluded.host_id, misses = 0""",
            (vm_uid, int(vm_id), int(host_id)),
        )
        await db.commit()


async def set_holder(vm_uid: str, host_id: int) -> None:
    """The server ``host_id`` lists the machine and holds it now."""
    async with connection() as db:
        await db.execute("UPDATE hyperv_machines SET host_id = ?, misses = 0 WHERE vm_uid = ?", (int(host_id), vm_uid))
        await db.commit()


async def count_miss(vm_uid: str) -> int:
    """One more complete read of its holder did not list the machine; how
    many in a row now."""
    async with connection() as db:
        cursor = await db.execute(
            "UPDATE hyperv_machines SET misses = misses + 1 WHERE vm_uid = ? RETURNING misses", (vm_uid,)
        )
        row = await cursor.fetchone()
        await db.commit()
        return int(row["misses"]) if row else 0


async def sighters(vm_uid: str, except_host: int | None, fresh_seconds: int) -> list[int]:
    """The other servers that listed the machine within ``fresh_seconds``."""
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            f"""SELECT host_id FROM hyperv_sightings
               WHERE vm_uid = ? AND host_id <> ? AND seen_at >= NOW() - {_INTERVAL} ORDER BY host_id""",  # nosec B608 - a constant fragment
            (vm_uid, int(except_host or 0), fresh_seconds),
        )
        return [int(row["host_id"]) for row in await cursor.fetchall()]


async def released(host_id: int, vm_uid: str, claimant: int, received_at: str, fresh_seconds: int) -> bool:
    """Whether the server ``host_id`` no longer holds the machine in place:
    its agent is not enrolled any more, or it has read its machines in full
    and does not list this one. A stale holder also yields to a fresh,
    complete list. Check the exact report being synced, not a replacement
    that may have arrived since the caller read the machine."""
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            f"""SELECT r.complete_at IS NOT NULL AS complete,
                       EXISTS (SELECT 1 FROM hyperv_sightings s
                               WHERE s.host_id = r.host_id AND s.vm_uid = ?) AS listed,
                       r.received_at < NOW() - {_INTERVAL} AND EXISTS (
                           SELECT 1 FROM hyperv_reports c
                           WHERE c.host_id = ? AND c.received_at = CAST(CAST(? AS TEXT) AS TIMESTAMPTZ)
                             AND c.complete_at = c.received_at AND c.received_at >= NOW() - {_INTERVAL}
                       ) AS stale_takeover
                FROM hyperv_reports r WHERE r.host_id = ?""",  # nosec B608 - a constant fragment
            (vm_uid, fresh_seconds, int(claimant), received_at, fresh_seconds, int(host_id)),
        )
        row = await cursor.fetchone()
        return row is None or bool(row["stale_takeover"]) or (bool(row["complete"]) and not bool(row["listed"]))


async def record_bindings() -> dict[str, dict[str, int]]:
    """Which record every Hyper-V identity is: ``clusters`` by the uid of
    its failover cluster or stand-alone server and ``machines`` by the
    machine's identity, each the id of its cluster or virtual machine
    record."""
    async with connection(read_only=True) as db:
        cursor = await db.execute("SELECT cluster_uid, cluster_id FROM hyperv_clusters")
        clusters = {str(r["cluster_uid"]): int(r["cluster_id"]) for r in rows_to_list(await cursor.fetchall())}
        cursor = await db.execute("SELECT vm_uid, vm_id FROM hyperv_machines")
        machines = {str(r["vm_uid"]): int(r["vm_id"]) for r in rows_to_list(await cursor.fetchall())}
    return {"clusters": clusters, "machines": machines}
