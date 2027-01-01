"""The sync that mirrors what the Windows agents of Hyper-V servers report as
virtualization records: clusters, member hosts and virtual machines. No
routes here; ``netcontrol.routes.server_agents`` stores a report and its
loop calls ``sync_pending`` through ``netcontrol.routes.hyperv_monitoring``,
which then records availability and measured values from the same reports.

The rules are those of the vSphere sync (``netcontrol.routes.virtualization``,
whose helpers this uses; the pure mapping is
``netcontrol.integrations.hyperv.records``): a cluster record is seeded once
and never written again; a server is linked to its cluster once per
placement, so a membership a person removed is not put back; a
``discovered`` machine follows the report, one a person edited (``manual``)
keeps every value; a machine that is gone is set ``offline``, never deleted;
what the agent did not read is left as it is.

What differs is where the data comes from: every server reports only itself.

- **A cluster** is the failover cluster a server names, or the server alone.
  A server joins the record of a failover cluster other servers are already
  in only when one of them and the newcomer name each other among the
  cluster's nodes (by their inventory host names). Otherwise it stands on
  its own (``unconfirmed_cluster``): a server cannot put itself into
  another's cluster by naming it.
- **A machine is one record, by its Hyper-V identity**, whichever server
  lists it. The server that holds it writes its values. Another server that
  lists it takes it over only when the holder has let go: the holder read
  its machines in full and no longer lists it, its agent is no longer
  enrolled, or the failover cluster both servers are in has the holder
  down (a node that is down cannot say so itself). Until then the record stays as it is (``held``): during a move,
  with a holder that stopped reporting, or with a copy on two servers, the
  machine is never counted twice and the last sender does not win.
- **A machine its holder no longer lists** goes to the one other server
  that lists it now (``moved``). When none does, it is set ``offline`` only
  after ``VIRTUALIZATION_MISSES`` complete reads in a row, so the gap of a
  move is not shown as an outage.
- **A server without the role** gets no record. A read that failed or was
  cut short proves no machine gone.

Each run reads only what is stored, so one that stopped halfway (a restart)
is simply done again: the report waits until a sync has finished with it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import routes.database as db
from routes.db import hyperv as store

from netcontrol import server_agent_protocol as protocol
from netcontrol.integrations.hyperv import records
from netcontrol.routes.virtualization import _free_name, _mark_vanished, _sync_cluster_type, _sync_interfaces
from netcontrol.virtualization import DESCRIPTION_MAX, NAME_MAX

LOGGER = logging.getLogger("plexus.virtualization")

HYPERV_SYNC_USER = "hyperv-sync"
_COUNTS = (
    "clusters_created",
    "hosts_linked",
    "hosts_unlinked",
    "unconfirmed_cluster",
    "created",
    "updated",
    "unchanged",
    "kept_manual",
    "moved",
    "held",
    "offline",
    "skipped",
    "failed",
)
# One sync at a time in this process: two servers' reports can be about one machine.
_SYNCING = asyncio.Lock()


def _hyperv(stored: dict) -> dict[str, Any]:
    return (stored.get("report") or {}).get("hyperv") or {}


# ── The server's cluster ─────────────────────────────────────────────────────


async def _vouched(host: dict, hyperv: dict, cluster_uid: str) -> bool:
    """Whether the server may join a cluster record that exists: nobody is
    placed in it, or it and a server placed there name each other as nodes."""
    members = await store.placed_reports(cluster_uid, int(host["id"]))
    if not members:
        return True
    for member in members:
        member_host = await db.get_host(int(member["host_id"]))
        if member_host is None:
            continue
        if records.names_host(_hyperv(member), host) and records.names_host(hyperv, member_host):
            return True
    return False


async def _create_cluster(host: dict, cluster_uid: str, name: str, summary: dict[str, int]) -> int | None:
    type_id = await _sync_cluster_type(records.CLUSTER_TYPE, records.CLUSTER_TYPE_DESCRIPTION, HYPERV_SYNC_USER)
    label = str(host.get("hostname") or host["id"]).strip()[:NAME_MAX]
    kind = "Failover cluster" if name else "Single server"
    values = {
        "cluster_type_id": type_id,
        "origin": "discovered",
        "description": f"{kind} of Microsoft Hyper-V, first reported by {label}."[:DESCRIPTION_MAX],
    }
    stem = name or label
    # Another cluster has the name already: tell them apart by the product, then by the server.
    for candidate in (stem, records.suffixed(stem, "Hyper-V"), records.suffixed(stem, f"Hyper-V {host['id']}")):
        try:
            row = await db.create_cluster({**values, "name": candidate}, user=HYPERV_SYNC_USER)
        except db.VirtualizationNameTaken:
            continue
        await store.bind_cluster(cluster_uid, int(row["id"]))
        summary["clusters_created"] += 1
        return int(row["id"])
    LOGGER.warning("virtualization: no free name for the Hyper-V cluster of host %s", host["id"])
    summary["skipped"] += 1
    return None


async def _sync_made_link(cluster_id: int, host_id: int) -> bool:
    return any(
        int(h["id"]) == host_id and h.get("added_by") == HYPERV_SYNC_USER
        for h in await db.list_cluster_hosts(cluster_id)
    )


async def _place(host: dict, stored: dict, summary: dict[str, int]) -> int | None:
    """The id of the cluster record the reporting server belongs in, created
    and linked when its placement changed; ``None`` when it has none (no
    role, or nothing read yet)."""
    host_id = int(host["id"])
    hyperv = _hyperv(stored)
    current = int(stored["cluster_id"]) if stored.get("cluster_id") else None
    if hyperv.get("status") != "ok":
        # No role or no read: nothing is created; what was placed stays.
        return current
    claimed = records.claimed_cluster(host_id, hyperv)
    if claimed is None:
        if current is not None:
            return current
        # The failover cluster could not be read and the server was never placed: on its own for now.
        claimed = (records.standalone_uid(host_id), "")
    cluster_uid, name = claimed
    if name and cluster_uid != stored.get("cluster_uid") and await store.get_cluster_id(cluster_uid) is not None:
        if not await _vouched(host, hyperv, cluster_uid):
            LOGGER.warning("virtualization: host %s names a Hyper-V cluster whose servers do not name it", host_id)
            summary["unconfirmed_cluster"] += 1
            cluster_uid, name = records.standalone_uid(host_id), ""
    if cluster_uid == stored.get("cluster_uid") and current is not None:
        return current
    cluster_id = await store.get_cluster_id(cluster_uid)
    if cluster_id is None:
        cluster_id = await _create_cluster(host, cluster_uid, name, summary)
        if cluster_id is None:
            return current
    if current is not None and current != cluster_id and await _sync_made_link(current, host_id):
        await db.remove_cluster_host(current, host_id)
        summary["hosts_unlinked"] += 1
    if await db.add_cluster_host(cluster_id, host_id, user=HYPERV_SYNC_USER):
        summary["hosts_linked"] += 1
    await store.set_placement(host_id, cluster_uid, cluster_id)
    return cluster_id


# ── Its machines ─────────────────────────────────────────────────────────────


async def _let_go(holder: int, host_id: int, uid: str) -> bool:
    """Whether the server ``holder`` no longer holds the machine in place
    against ``host_id``: it said so itself (``store.released``), or it
    cannot, because the failover cluster both are placed in has it down. Only
    a server of the same cluster record is believed about that."""
    if await store.released(holder, uid):
        return True
    mine, theirs = await store.get_report(host_id), await store.get_report(holder)
    if mine is None or theirs is None or not mine.get("cluster_id"):
        return False
    cluster_uid = str(mine.get("cluster_uid") or "")
    if cluster_uid != theirs.get("cluster_uid") or cluster_uid == records.standalone_uid(host_id):
        return False
    holder_host = await db.get_host(holder)
    return holder_host is not None and records.node_state(_hyperv(mine), holder_host) == "down"


async def _sync_machine(
    host_id: int, cluster_id: int | None, uid: str, machine: dict, bound: dict | None, summary: dict[str, int]
) -> None:
    """Write what the server ``host_id`` reports of one machine, when the
    server holds it or may take it over."""
    holder = bound.get("holder_id") if bound else None
    taking = bound is not None and holder != host_id
    if taking and holder is not None and not await _let_go(int(holder), host_id, uid):
        # Its holder has not let go: the record stays as it is.
        summary["held"] += 1
        return
    if cluster_id is None:
        summary["skipped"] += 1
        return
    if bound is not None and bound.get("origin") == "manual":
        # A person owns the values; where it runs is still followed.
        if taking or bound.get("misses"):
            await store.set_holder(uid, host_id)
        summary["kept_manual"] += 1
        return
    spec = records.vm_record(machine)
    status = spec["status"] or (str(bound["status"]) if bound else None)
    if status is None:
        # No state to give a new record yet: the next report may tell.
        summary["skipped"] += 1
        return
    vm_id = int(bound["id"]) if bound else None
    name = await _free_name(cluster_id, spec["name"], uid[: records.SUFFIX_CHARS], vm_id)
    if name is None:
        LOGGER.warning("virtualization: no free name for Hyper-V machine %s in cluster %s", uid, cluster_id)
        summary["skipped"] += 1
        return
    values: dict[str, Any] = {"name": name, "cluster_id": cluster_id, "status": status, **spec["values"]}
    outcome = "created"
    if bound is None:
        row = await db.create_virtual_machine({**values, "origin": "discovered"}, user=HYPERV_SYNC_USER)
        vm_id = int(row["id"])
        await store.bind_machine(uid, vm_id, host_id)
    else:
        differing = {k: v for k, v in values.items() if bound.get(k) != v}
        outcome = "updated" if differing else "unchanged"
        if differing:
            await db.update_virtual_machine(int(bound["id"]), differing, HYPERV_SYNC_USER)
        if taking or bound.get("misses"):
            await store.set_holder(uid, host_id)
    if taking:
        LOGGER.info("virtualization: Hyper-V machine %s moved from host %s to host %s", uid, holder, host_id)
        outcome = "moved"
    assert vm_id is not None  # nosec B101 - bound or just created
    if spec["interfaces"] is not None:
        if await _sync_interfaces(vm_id, spec["interfaces"], HYPERV_SYNC_USER) and outcome == "unchanged":
            outcome = "updated"
    summary[outcome] += 1


async def _no_longer_listed(host_id: int, uid: str, bound: dict, summary: dict[str, int]) -> None:
    """The holder read its machines in full and does not list this one: it
    goes to the one other server that lists it now, or counts as missed."""
    others = await store.sighters(uid, host_id, protocol.VIRTUALIZATION_STALE_SECONDS)
    if len(others) == 1:
        other = await store.get_report(others[0])
        rows, _ = records.machine_rows(_hyperv(other)) if other else (None, False)
        listed = [row for row in rows or [] if records.vm_uid(row) == uid]
        if other is not None and len(listed) == 1 and other.get("cluster_id"):
            await _sync_machine(others[0], int(other["cluster_id"]), uid, listed[0], bound, summary)
            return
    if others:
        # Two servers list it, or the one that does is not placed yet: it stays where it was.
        summary["held"] += 1
        return
    if await store.count_miss(uid) >= protocol.VIRTUALIZATION_MISSES:
        await _mark_vanished(bound, summary, HYPERV_SYNC_USER)


async def _machines(host_id: int, cluster_id: int | None, stored: dict, summary: dict[str, int]) -> None:
    rows, complete = records.machine_rows(_hyperv(stored))
    if rows is None:
        # The list was not read: the report says nothing about any machine.
        return
    duplicates = records.duplicate_uids(rows)
    bound = await store.bindings(host_id, [records.vm_uid(row) for row in rows])
    seen: set[str] = set()
    # In the order of their identity, so two machines with one name get the same names on every run.
    for machine in sorted(rows, key=records.vm_uid):
        uid = records.vm_uid(machine)
        seen.add(uid)
        if not uid or uid in duplicates:
            # Two rows with one identity cannot be told apart. It was listed all the same.
            summary["skipped"] += 1
            continue
        try:
            await _sync_machine(host_id, cluster_id, uid, machine, bound.get(uid), summary)
        except Exception:
            summary["failed"] += 1
            LOGGER.warning("virtualization: Hyper-V sync of machine %s failed", uid, exc_info=True)
    if not complete:
        return
    for uid, row in bound.items():
        if row.get("holder_id") == host_id and uid not in seen:
            try:
                await _no_longer_listed(host_id, uid, row, summary)
            except Exception:
                summary["failed"] += 1
                LOGGER.warning("virtualization: Hyper-V sync of machine %s failed", uid, exc_info=True)


async def _retire_unreported(summary: dict[str, int]) -> None:
    """Set the discovered machines no enrolled server holds offline, unless a
    server lists them now (its next report takes them over). They are kept,
    like the machines of a deleted vSphere source."""
    for row in await store.unreported():
        if row.get("origin") != "discovered" or row.get("status") == "offline":
            continue
        if not await store.sighters(str(row["vm_uid"]), None, protocol.VIRTUALIZATION_STALE_SECONDS):
            await _mark_vanished(row, summary, HYPERV_SYNC_USER)


async def retire_unreported_machines() -> int:
    """``_retire_unreported`` on its own, after an agent was revoked.
    Returns how many machines changed."""
    summary = {"offline": 0}
    async with _SYNCING:
        await _retire_unreported(summary)
    return summary["offline"]


async def sync_hyperv_host(host_id: int, *, claimed: dict[int, str] | None = None) -> dict[str, int]:
    """Mirror the stored report of the server ``host_id`` as its cluster,
    its membership and its virtual machines; see the module docstring. A
    machine that fails is logged and skipped. Returns counts
    (``clusters_created``, ``hosts_linked``, ``hosts_unlinked``,
    ``unconfirmed_cluster``, ``created``, ``updated``, ``unchanged``,
    ``kept_manual``, ``moved``, ``held``, ``offline``, ``skipped``,
    ``failed``), or ``{}`` when the server has no stored report. Add the
    report to ``claimed`` only if this pass won the right to measure it."""
    async with _SYNCING:
        stored = await store.get_report(host_id)
        host = await db.get_host(host_id)
        if stored is None or host is None:
            return {}
        summary = dict.fromkeys(_COUNTS, 0)
        cluster_id = await _place(host, stored, summary)
        await _machines(host_id, cluster_id, stored, summary)
        await _retire_unreported(summary)
        won = await store.mark_synced(host_id, stored["received_at"], summary)
        if won and claimed is not None:
            claimed[host_id] = stored["received_at"]
    LOGGER.info("virtualization: Hyper-V sync of host %s %s", host_id, summary)
    return summary


async def sync_pending(*, claimed: dict[int, str] | None = None) -> int:
    """Sync every report that still waits, oldest first; one server's
    failure does not stop the others. Return the number this pass synced
    and, when requested, their exact host and receipt times in ``claimed``."""
    synced: dict[int, str] = {}
    for host_id in await store.pending():
        try:
            await sync_hyperv_host(host_id, claimed=synced)
        except Exception as exc:  # noqa: BLE001 - the report keeps waiting and is tried again
            LOGGER.warning("virtualization: Hyper-V sync of host %s failed (%s)", host_id, type(exc).__name__)
    if claimed is not None:
        claimed.update(synced)
    return len(synced)
