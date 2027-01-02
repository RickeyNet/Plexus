"""Monitoring of the Microsoft Hyper-V servers that report through their
Windows agents: availability and SLA, measured values with their alerts, and
the Windows version each server runs. No routes here;
``netcontrol.routes.server_agents`` calls ``run_pass`` from its loop.

Every server reports only itself and at its own time, so there is no
collection to hang this on. Each pass (once a minute):

1. syncs the reports that wait (``hyperv_virtualization.sync_pending``), so
   the machine each server holds is settled first;
2. puts one inventory together from everything stored
   (``hyperv.availability.build_inventory``: every stored report with its
   age, every bound machine);
3. hands it to the shared availability tracker
   (``topology_availability.record_snapshot_states``, provider ``hyperv``,
   one source for every server) when a report was synced in this pass or
   when the states it gives differ from the ones last recorded: a report
   that grows old turns its server and machines ``unknown`` with no new
   report at all;
4. stores the measured values of the servers whose report was synced in
    this pass, their machines and the volumes they witness, and judges the alerts on them
   (``entity_values.record_hyperv_values``). A report is measured once: a
   server that did not report in this pass gets no new value.

Nothing is kept between passes but a fingerprint of the states last
recorded, in memory. After a restart the first pass records again; the
tracker stores a state only when it changed, so nothing is counted twice and
an alert that is open stays open. The states and their history are the
tracker's (``routes.db.topology_availability``): uptime, outages, SLA
targets, mutes and alerts work as for every other source.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

import routes.database as db
from routes.db import hyperv as store

from netcontrol import server_agent_protocol as protocol
from netcontrol.integrations.hyperv import availability
from netcontrol.integrations.software.versions import WINDOWS_SERVER_PLATFORM, windows_server_version
from netcontrol.routes import entity_values, hyperv_virtualization, topology_availability as tracking
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.hyperv_monitoring")

PROVIDER = availability.PROVIDER
DOMAIN = availability.DOMAIN
# The source name of a tracked device in Software Versions.
TRACKER_SOURCE = PROVIDER

# One recording at a time in this process.
_RECORDING = asyncio.Lock()
# The fingerprint of the states last handed to the tracker; None: not yet in this process.
_LAST: str | None = None


async def build_inventory(reports: list[dict] | None = None) -> dict[str, Any]:
    """The inventory of every Hyper-V server that reports, from what is
    stored now (``hyperv.availability.build_inventory``)."""
    if reports is None:
        reports = await store.domain_reports()
    # Prior identities survive an unread list, including across a restart.
    previous = await db.list_topology_entity_states(PROVIDER, DOMAIN, "service") if reports else []
    return availability.build_inventory(
        reports,
        await store.held_machines(),
        stale_seconds=protocol.VIRTUALIZATION_STALE_SECONDS,
        health_stale_seconds=protocol.OFFLINE_SECONDS,
        misses_limit=protocol.VIRTUALIZATION_MISSES,
        previous_services=previous,
    )


def snapshot_of(inventory: dict[str, Any]) -> dict[str, Any]:
    """The inventory in the shape the availability tracker reads."""
    return {
        "provider": PROVIDER,
        "org": {"name": availability.SOURCE_NAME},
        availability.INVENTORY_KEY: inventory,
    }


def _fingerprint(entities: list[dict[str, Any]]) -> str:
    """Include storage receipt times: even unchanged states can supersede
    older observations. Measured values themselves aren't part of the mark."""
    rows = sorted(
        (
            e["entity_type"], e["entity_id"], e["name"], e["state"], e["raw_status"], e["model"], e["host_id"] or 0,
            e["meta"].get("observed_epoch"), e["meta"].get("storage_complete_epoch"),
        )
        for e in entities
    )
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode("utf-8")).hexdigest()


def _reported_by(inventory: dict[str, Any], hosts: set[int]) -> dict[str, Any]:
    """The part of the inventory the servers ``hosts`` reported: themselves
    and the machines they hold, plus shared volumes once per selected witness."""
    return {
        "hosts": [h for h in inventory["hosts"] if h["host_id"] in hosts],
        "clusters": [],
        "virtual_machines": [vm for vm in inventory["virtual_machines"] if vm["holder_id"] in hosts],
        "datastores": [v for v in inventory["datastores"] if v["reporter_id"] in hosts],
    }


async def record(synced: Iterable[int] | Mapping[int, str] = (), *, now: str | None = None) -> dict[str, Any] | None:
    """Record the availability of everything the Hyper-V servers report and
    the measured values of the servers in ``synced`` (the ones whose report
    was synced since the last call). The scheduled pass supplies their
    receipt times to match against the inventory. Returns what the tracker did, with
    ``values`` (what ``record_hyperv_values`` did); ``None`` when nothing
    was synced and no state differs from the last recording."""
    global _LAST
    async with _RECORDING:
        reports = await store.domain_reports()
        # A newer report may have replaced the claimed one after the sync.
        # Match against the very rows used for the inventory, not a second read.
        if isinstance(synced, Mapping):
            fresh = {r["host_id"] for r in reports if synced.get(r["host_id"]) == r["received_at"]}
        else:
            fresh = {int(host_id) for host_id in synced}
        inventory = await build_inventory(reports)
        mark = _fingerprint(availability.entity_records(inventory))
        if not fresh and mark == _LAST:
            return None
        if _LAST is None and not fresh and not inventory["hosts"] and not inventory["virtual_machines"]:
            # Nothing reports: record only when the tracker still follows something that is gone now.
            if not await db.list_topology_entity_states(PROVIDER, DOMAIN):
                _LAST = mark
                return None
        result = await tracking.record_snapshot_states(PROVIDER, DOMAIN, snapshot_of(inventory), now=now)
        if result.get("tracked") or not (inventory["hosts"] or inventory["virtual_machines"]):
            _LAST = mark  # a recording that failed is done again by the next pass
        # With no server in ``fresh`` this stores nothing; it still closes the
        # rule alerts of what the tracker has just stopped following.
        values = await entity_values.record_hyperv_values(DOMAIN, _reported_by(inventory, fresh), now=now)
        return {**result, "values": values}


async def run_pass() -> int:
    """One scheduled pass: sync the reports that wait, then ``record``.
    Returns how many reports were synced. A failure of the recording is
    logged and leaves the sync done; the next pass records again."""
    claimed: dict[int, str] = {}
    done = await hyperv_virtualization.sync_pending(claimed=claimed)
    try:
        await record(claimed)
    except Exception as exc:  # noqa: BLE001 - the reports are stored and synced; the next pass records
        LOGGER.warning("Hyper-V monitoring not recorded (%s)", type(exc).__name__)
    return done


async def forget_removed() -> None:
    """After an agent was revoked: stop following its server and the
    machines no server holds any more, now and not at the next pass. Their
    open alerts are closed by the tracker. Never raises."""
    try:
        await record()
    except Exception as exc:  # noqa: BLE001 - the next pass records
        LOGGER.warning("Hyper-V monitoring not recorded after a revocation (%s)", type(exc).__name__)


# ── Software Versions ────────────────────────────────────────────────────────


async def tracked_devices() -> list[dict[str, Any]]:
    """One Software Versions entry per Hyper-V server whose agent names the
    version of Windows it runs (platform ``windows-server``, key
    ``hyperv:<inventory host id>``, linked to that host): the version with
    its update revision when the posture report gives it
    (``10.0.20348.2227``), else the base version of the health report. A
    server whose version was not read is left out. The version of Hyper-V
    is that of Windows; virtual machines are not tracked (what runs in a
    guest is not read)."""
    devices: list[dict[str, Any]] = []
    for host in (await build_inventory())["hosts"]:
        version = windows_server_version(host["os"]["version"])
        if not version:
            continue
        devices.append(
            {
                "device_key": f"{TRACKER_SOURCE}:{host['host_id']}",
                "source": TRACKER_SOURCE,
                "org_ref": DOMAIN,
                "host_id": host["host_id"],
                "name": host["name"],
                "model": availability.host_model(host),
                "serial": "",
                "site": host["cluster"],
                "org_name": availability.SOURCE_NAME,
                "platform": WINDOWS_SERVER_PLATFORM,
                "version": version,
                "raw_version": host["os"]["version"],
            }
        )
    return devices
