"""
source_import.py -- Import the devices a topology source found into the inventory.

After a Meraki organization, Cato account, Cisco FMC, Palo Alto Panorama,
Appgate SDP collective or OPNsense firewall has been collected, an administrator can add the
devices of its latest collection to an inventory group in one step, and
with them:

  - assign an existing SNMP profile to the group, which is what turns on
    SNMP polling for its hosts (every inventory host is pinged by the
    monitoring poller; SNMP follows from the group's profile, and polling
    as a whole from the monitoring switch in Settings);
  - create a daily configuration backup policy for the group, with a
    credential the administrator already has, when some of the devices are
    of a platform Config Backups can read.

Nothing is imported automatically. A device already in the inventory is
skipped and reported; its link to the source device is recorded when it has
none, and a Cato Socket among them gets the Cato Socket device type. Such a
Socket in mode ``source`` (imported before Sockets were polled) is set to
``full``; a mode of ``off`` or ``ping`` is kept. No credential or SNMP
community is ever created here.

Each host added or found is linked to the source device it is
(``hosts.source_provider`` / ``source_org_ref`` / ``source_device_id``,
migration 0167), and a host the import adds is monitored from the source
(monitoring mode ``source``, ``netcontrol.monitoring_mode``): not polled,
its up/down is the device's state in the source's collections. A Cato
Socket is the exception: it is polled (mode ``full``), so its SNMP readings
and reachability come from its own LAN address, and its Cato status stays
the source's. The mode is
set on the group when the import creates it (one switch then changes every
imported host), and on each added host when it goes into an existing group
(the group's other hosts keep their mode). The hosts imported before links
existed are linked best effort by ``monitored_hosts.backfill_source_links``,
run at every import for the source and by
``POST /api/sources/link-inventory-hosts`` for every source.

Which devices qualify and what Plexus can do with each is decided by
``netcontrol.integrations.inventory_import`` from the snapshot alone.

Registered admin-only, behind both the ``topology`` and ``inventory``
features.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from itertools import batched
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

import netcontrol.routes.state as state
from netcontrol import monitored_hosts, monitoring_mode
from netcontrol.integrations.inventory_import import (
    CATO_SOCKET_DEVICE_TYPE,
    PROVIDER_NOTES,
    fabric_conflict,
    importable_devices,
)
from netcontrol.integrations.provider_keys import FABRIC_PROVIDERS, provider_key
from netcontrol.routes import meraki_topology
from netcontrol.routes.config_backups import ConfigBackupPolicyCreate, create_backup_policy
from netcontrol.routes.inventory import (
    BULK_ADD_MAX_HOSTS,
    HostBulkEntry,
    _bulk_add,
    _check_snmp_profile_id,
    assign_group_snmp_profile,
)
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    _get_session,
    credential_session,
    require_credential_access,
)

router = APIRouter()

# The longest inventory group name an import creates (the Topology page's
# "Add to inventory" uses the same limit).
GROUP_NAME_MAX = 120


class ImportDevicesRequest(BaseModel):
    # Node ids (``key``) from GET /api/sources/{org_ref}/importable-devices.
    device_keys: list[str] = Field(min_length=1, max_length=BULK_ADD_MAX_HOSTS)
    # Exactly one of: an existing group, or the name of a new top-level group.
    group_id: int | None = None
    new_group_name: str | None = Field(default=None, max_length=200)
    # An existing SNMP profile to assign to the group; none leaves it as it is.
    snmp_profile_id: str | None = Field(default=None, max_length=100)
    # A credential to create a daily backup policy for the group with; none: no policy.
    backup_credential_id: int | None = None

    model_config = ConfigDict(extra="forbid")


def _group_name(raw: str | None) -> str:
    return re.sub(r"\s+", " ", str(raw or "")).strip()[:GROUP_NAME_MAX].strip()


async def _inventory_hosts() -> list[dict]:
    """Every inventory host, with the name of its group."""
    names = {g["id"]: g.get("path") or g["name"] for g in await db.get_all_groups()}
    return [{**h, "group_name": names.get(h.get("group_id"), "")} for h in await db.get_all_hosts()]


async def _candidates(org_ref: int) -> tuple[dict, dict | None, dict[str, Any]]:
    """The source, the metadata of its latest collection and what of it can be imported."""
    org = await meraki_topology._get_org_or_404(org_ref)
    latest = await meraki_topology.latest_snapshot_of(org_ref)
    meta, snapshot = latest if latest else (None, None)
    provider = meraki_topology._provider_of(org)
    hosts = await _inventory_hosts()
    if provider in FABRIC_PROVIDERS:
        # Re-read after loading the snapshot and hosts: a successful edit in
        # another session invalidates both the picker and a stale POST.
        org = await meraki_topology._get_org_or_404(org_ref)
        revision = ((snapshot or {}).get("collection") or {}).get("access_revision", 0)
        if revision != org["options"].get("_access_revision", 0):
            label = "APIC" if provider == meraki_topology.PROVIDER_ACI else "Manager"
            return org, None, {
                "devices": [],
                "reason": f"{label} access changed. Choose Collect Now before importing devices.",
            }
    aliases: list[dict] = []
    if provider not in FABRIC_PROVIDERS and snapshot:
        fabric_ids = (h["id"] for h in hosts if h.get("source_provider") in FABRIC_PROVIDERS)
        for batch in batched(fabric_ids, BULK_ADD_MAX_HOSTS):
            aliases.extend(await db.get_ip_aliases_for_hosts(list(batch)))
    found = importable_devices(snapshot, provider, hosts, org_ref=org_ref, aliases=aliases)
    return org, meta, found


@router.get("/api/sources/{org_ref}/importable-devices")
async def importable_devices_api(org_ref: int):
    """The devices of the source's latest collection that can be added to
    the inventory, each with the device type it would get, whether it is in
    the inventory already and what Plexus can do with it."""
    org, meta, found = await _candidates(org_ref)
    provider = provider_key(meraki_topology._provider_of(org))
    # Only Sockets in source mode can be selected again. Use the inventory's
    # effective mode, including inherited settings and standing Off rules.
    sockets = [d["existing"] for d in found["devices"] if d["existing"] and d["device_type"] == CATO_SOCKET_DEVICE_TYPE]
    if sockets:
        hosts = await db.get_monitoring_mode_hosts(host_ids={s["host_id"] for s in sockets})
        modes = {h["host_id"]: monitored_hosts.describe(h)["effective_monitoring_mode"] for h in hosts}
        for socket in sockets:
            socket["effective_monitoring_mode"] = modes.get(socket["host_id"])
    return {
        "org_ref": org_ref,
        "org_name": org["name"],
        "provider": provider,
        "snapshot_id": meta["id"] if meta else None,
        "collected_at": meta.get("created_at") if meta else None,
        "devices": found["devices"],
        "reason": found["reason"],
        "provider_note": PROVIDER_NOTES.get(provider, ""),
        "suggested_group_name": _group_name(org["name"]),
        "max_devices": BULK_ADD_MAX_HOSTS,
        "monitoring_enabled": bool(state.MONITORING_CONFIG.get("enabled")),
    }


@router.post("/api/sources/{org_ref}/import-devices")
async def import_devices_api(org_ref: int, body: ImportDevicesRequest, request: Request):
    """Add the chosen devices of the source's latest collection to an
    inventory group (created when asked), optionally assign the group an
    SNMP profile and give it a daily backup policy. Devices already in the
    inventory keep their address and group. A missing source link is filled
    in, and a Cato Socket gets its device type and switches from source
    monitoring to full polling."""
    session = _get_session(request)
    org, meta, found = await _candidates(org_ref)
    if meta is None:
        raise HTTPException(409, found["reason"])
    by_key = {d["key"]: d for d in found["devices"]}

    # ── Validate everything before writing anything ──────────────────────
    keys = list(dict.fromkeys(k.strip() for k in body.device_keys if k.strip()))
    if not keys:
        raise HTTPException(400, "Select at least one device")
    unknown = [k for k in keys if k not in by_key]
    if unknown:
        listed = ", ".join(unknown[:5]) + (f" and {len(unknown) - 5} more" if len(unknown) > 5 else "")
        raise HTTPException(400, f"Not devices of the latest collection of this source: {listed}")
    selected = [by_key[k] for k in keys]
    for device in selected:
        if device.get("conflict"):
            raise HTTPException(409, f"{device['name']} ({device['ip']}): {device['conflict']}")

    new_name = _group_name(body.new_group_name)
    if (body.group_id is None) == (not new_name):
        raise HTTPException(400, "Give either group_id or new_group_name")
    group: dict | None = None
    if body.group_id is not None:
        group = await db.get_group(body.group_id)
        if not group:
            raise HTTPException(404, "Group not found")
    elif any(g.get("parent_id") is None and g["name"] == new_name for g in await db.get_all_groups()):
        raise HTTPException(409, f"A group named {new_name!r} already exists; choose it as the existing group")

    profile_id = _check_snmp_profile_id(body.snmp_profile_id or "") or ""

    if body.backup_credential_id is not None:
        if not any(d["capabilities"]["config_backup"] for d in selected):
            raise HTTPException(400, "None of the selected devices is of a platform Config Backups can read")
        await require_credential_access(
            body.backup_credential_id, session=credential_session(request), allow_service=True
        )

    # ── Group ────────────────────────────────────────────────────────────
    group_created = False
    if group is None:
        level = (await db.get_or_create_group_path([new_name], description=f"Imported from {org['name']}"))[-1]
        group_created = bool(level["created"])
        group = {"id": level["id"], "name": level["name"]}
    group_id = int(group["id"])

    # ── Hosts: skip existing ones (a Cato Socket is retyped below) ──────
    already = [
        {
            "key": d["key"],
            "hostname": d["name"],
            "ip_address": d["ip"],
            "reason": "Already in inventory",
            "host_id": d["existing"]["host_id"],
            "group_id": d["existing"]["group_id"],
        }
        for d in selected
        if d["existing"]
    ]
    to_add = [d for d in selected if not d["existing"]]
    result: dict[str, list] = {"added": [], "skipped": [], "errors": []}
    if to_add:
        entries = [
            HostBulkEntry(
                hostname=d["name"],
                ip_address=d["ip"],
                device_type=d["device_type"],
                # A Cato Socket's serial: its later polls and collections match the host by it.
                serial_number=d["serial"][:128] if d["device_type"] == CATO_SOCKET_DEVICE_TYPE else "",
            )
            for d in to_add
        ]
        result = await _bulk_add(entries, group_id, request)

    # ── Source links and monitoring mode ─────────────────────────────────
    provider = provider_key(meraki_topology._provider_of(org))
    key_by_ip = {d["ip"]: d["key"] for d in selected}
    type_by_ip = {d["ip"]: d["device_type"] for d in selected}
    added_ids = [int(a["id"]) for a in result["added"] if a.get("id") is not None]
    links = {int(a["id"]): key_by_ip.get(str(a.get("ip_address") or "")) for a in result["added"] if a.get("id")}
    # Recheck ownership after bulk add: an alias or a concurrent import can
    # reveal a collision the picker never saw. Only exact source matches
    # (already) are safe skips for an incoming fabric device.
    fabric = provider in FABRIC_PROVIDERS
    skipped = already if fabric else []
    matches = result["skipped"] if fabric else already + result["skipped"]
    host_ids = set(added_ids) | {int(row["host_id"]) for row in matches if row.get("host_id") is not None}
    current_hosts = await _monitoring_hosts_by_id(host_ids)
    for row in matches:
        host_id = row.get("host_id")
        owner = str(current_hosts.get(host_id, {}).get("source_provider") or "")
        if fabric or owner in FABRIC_PROVIDERS:
            result["errors"].append(
                {
                    "hostname": row["hostname"],
                    "ip_address": row["ip_address"],
                    "error": "Inventory address or name conflict. No link was made." if fabric else fabric_conflict(owner),
                }
            )
            continue
        skipped.append(row)
        if host_id is not None:
            links.setdefault(int(host_id), row.get("key") or key_by_ip.get(str(row.get("ip_address") or "")))
    linked = await _link_hosts(provider, org_ref, links, set(added_ids), current_hosts)
    # A Cato Socket is polled over SNMP (mode full); the other added hosts are monitored from their source.
    socket_ids = [
        int(a["id"])
        for a in result["added"]
        if a.get("id") is not None and type_by_ip.get(str(a.get("ip_address") or "")) == CATO_SOCKET_DEVICE_TYPE
    ]
    source_ids = [i for i in added_ids if i not in socket_ids]
    mode: dict[str, Any] = {"mode": monitoring_mode.MODE_SOURCE, "set_on": "none"}
    if source_ids and group_created:
        await db.set_group_monitoring_mode(group_id, monitoring_mode.MODE_SOURCE)
        mode["set_on"] = "group"
    elif source_ids:
        await db.set_hosts_monitoring_mode(source_ids, monitoring_mode.MODE_SOURCE)
        mode["set_on"] = "hosts"
    if socket_ids:
        await db.set_hosts_monitoring_mode(socket_ids, monitoring_mode.MODE_FULL)
        if not source_ids:
            # Only Cato Sockets were added: they are the hosts that were set, to full.
            mode = {"mode": monitoring_mode.MODE_FULL, "set_on": "hosts"}
    # The hosts added before links existed, for this source.
    try:
        backfill = await monitored_hosts.backfill_source_links(org_ref)
    except Exception:  # noqa: BLE001 - best effort; the import itself is done
        backfill = {"checked": 0, "linked": 0}

    # A Cato Socket already in the inventory gets its device type, and mode full instead of source.
    socket_keys = {d["key"] for d in selected if d["device_type"] == CATO_SOCKET_DEVICE_TYPE}
    already_socket_ids = sorted(h for h, key in links.items() if key in socket_keys and h not in added_ids)
    updated = await _mark_cato_sockets(already_socket_ids)

    # ── SNMP profile ─────────────────────────────────────────────────────
    snmp: dict[str, Any] = {"status": "none", "profile_id": "", "profile_name": ""}
    if profile_id:
        current = state.GROUP_SNMP_ASSIGNMENTS.get(group_id, "")
        if current and current != profile_id:
            kept = state.SNMP_PROFILES.get(current) or {}
            snmp = {"status": "kept", "profile_id": current, "profile_name": kept.get("name", "")}
        else:
            assigned = await assign_group_snmp_profile(group_id, profile_id)
            snmp = {"status": "assigned", "profile_id": profile_id, "profile_name": assigned["profile_name"]}

    # ── Backup policy ────────────────────────────────────────────────────
    backup: dict[str, Any] = {"status": "none", "policy_id": None, "name": ""}
    if body.backup_credential_id is not None:
        policies = await db.get_config_backup_policies(group_id)
        if policies:
            policy = policies[0]
            status = "exists"
        else:
            policy = await create_backup_policy(
                ConfigBackupPolicyCreate(
                    name=f"{group['name']} daily backup"[:200],
                    group_id=group_id,
                    credential_id=body.backup_credential_id,
                ),
                request,
            )
            status = "created"
        backup = {
            "status": status,
            "policy_id": policy.get("id"),
            "name": policy.get("name", ""),
            "interval_seconds": policy.get("interval_seconds"),
            "retention_days": policy.get("retention_days"),
        }

    await _audit(
        "meraki_topology",
        "import_devices",
        user=(session or {}).get("user", ""),
        detail=(
            f"org={org['name']} snapshot_id={meta['id']} group_id={group_id} group_created={group_created} "
            f"added={len(result['added'])} skipped={len(skipped)} errors={len(result['errors'])} "
            f"updated={len(updated)} "
            f"snmp_profile={snmp['status']} backup_policy={backup['status']}"
        ),
        correlation_id=_corr_id(request),
    )
    return {
        "ok": True,
        "group": {"id": group_id, "name": group["name"], "created": group_created},
        "added": result["added"],
        "skipped": skipped,
        "errors": result["errors"],
        "updated": updated,
        "polled": len(socket_ids),
        "counts": {"added": len(result["added"]), "skipped": len(skipped), "errors": len(result["errors"])},
        "snmp_profile": snmp,
        "backup_policy": backup,
        "monitoring_enabled": bool(state.MONITORING_CONFIG.get("enabled")),
        # How the added hosts are monitored, and the source links recorded.
        "monitoring_mode": mode,
        "source_links": {"linked": linked, "backfilled": backfill["linked"]},
    }


async def _monitoring_hosts_by_id(host_ids: Iterable[int]) -> dict[int, dict]:
    return {int(h["host_id"]): h for h in await db.get_monitoring_mode_hosts(host_ids=host_ids)}


async def _mark_cato_sockets(host_ids: list[int]) -> list[dict]:
    """Give each of these hosts the Cato Socket device type when it has
    another, and mode ``full`` when its effective mode is ``source`` (its own
    or its group's: earlier imports set it, and such a host is never polled
    over SNMP). ``off`` and ``ping`` are the user's choice and are kept; a
    host that needs neither change is not written. Returns the hosts changed,
    with their previous device type, their monitoring mode now
    (``monitoring_mode``) and, for those switched, the mode they had
    (``previous_monitoring_mode``)."""
    if not host_ids:
        return []
    current = await _monitoring_hosts_by_id(host_ids)
    changed: list[dict] = []
    polled_ids: list[int] = []
    for host_id in host_ids:
        host = current.get(host_id)
        if host is None or host.get("source_provider") in FABRIC_PROVIDERS:
            continue
        mode = monitored_hosts.describe(host)["effective_monitoring_mode"]
        retype = host.get("device_type") != CATO_SOCKET_DEVICE_TYPE
        from_source = mode == monitoring_mode.MODE_SOURCE
        if not retype and not from_source:
            continue
        if retype:
            await db.set_host_device_type(host_id, CATO_SOCKET_DEVICE_TYPE)
        entry = {
            "host_id": host_id,
            "hostname": str(host.get("hostname") or ""),
            "previous_device_type": str(host.get("device_type") or ""),
            "device_type": CATO_SOCKET_DEVICE_TYPE,
            "monitoring_mode": mode,
        }
        if from_source:
            polled_ids.append(host_id)
            entry["monitoring_mode"] = monitoring_mode.MODE_FULL
            entry["previous_monitoring_mode"] = mode
        changed.append(entry)
    if polled_ids:
        await db.set_hosts_monitoring_mode(polled_ids, monitoring_mode.MODE_FULL)
    return changed


async def _link_hosts(
    provider: str, org_ref: int, links: dict[int, str | None], added: set[int], current: dict[int, dict] | None = None
) -> int:
    """Record the source device of each host (``links``: host id -> node
    id). An added host always gets its link; a host already in the
    inventory only when it has none. Returns how many were written."""
    if not links:
        return 0
    if current is None:
        current = await _monitoring_hosts_by_id(links)
    written = 0
    for host_id, device_id in links.items():
        host = current.get(host_id)
        if not device_id or host is None:
            continue
        if host_id not in added and monitoring_mode.has_source_link(host):
            continue
        await db.set_host_source_link(host_id, provider, org_ref, device_id)
        written += 1
    return written


@router.post("/api/sources/link-inventory-hosts")
async def link_inventory_hosts_api(request: Request):
    """Link the inventory hosts with no source link to a device of the
    stored collections, best effort (``monitored_hosts.backfill_source_links``:
    the device the collection matched to the host, else the one with its
    address, else the one with its name). Changes no host's monitoring mode."""
    session = _get_session(request)
    result = await monitored_hosts.backfill_source_links()
    await _audit(
        "meraki_topology",
        "link_inventory_hosts",
        user=(session or {}).get("user", ""),
        detail=f"checked={result['checked']} linked={result['linked']}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, **result}
