"""Read-only configuration backups of the BIG-IP appliance answering a source."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

import routes.database as db

from netcontrol.integrations.bigip import config, source
from netcontrol.integrations.bigip.client import BigIpApiError
from netcontrol.integrations.bigip.collector import collect_extras, device_key, is_true, management_ip, self_device
from netcontrol.telemetry import configure_logging

if TYPE_CHECKING:
    from netcontrol.routes.device_config import DeviceConfig

LOGGER = configure_logging("plexus.bigip")
READ_ONLY = "BIG-IP backups are read only. Restore and revert are unavailable."
NO_BACKUP = "Collect the BIG-IP source or run a backup policy for this appliance first."
NO_SOURCE = "Collect this appliance's own BIG-IP source. Check its chassis ID and management address."
_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


class BackupError(RuntimeError):
    """Only safe, fixed messages may reach policy error rows and capture jobs."""


def source_lock(org_ref: int) -> asyncio.Lock:
    # Serialize the read as well as the store: an earlier topology pass must
    # not overwrite a newer policy capture after waiting for the host lock.
    return _locks.setdefault(org_ref, asyncio.Lock())


def is_host(host: dict) -> bool:
    # Imported devices normally have the icmp_only driver.
    return host.get("source_provider") == source.PROVIDER or host.get("device_type") == source.PROVIDER


def is_config(text: str | None) -> bool:
    return (text or "").startswith(config.HEADER)


def is_capture(row: dict) -> bool:
    return str(row.get("capture_method") or "").startswith("bigip-")


async def snapshot_text(host_id: int) -> str:
    row = await db.get_newest_host_config_backup(host_id)
    if not row or not is_config(row.get("config_text")):
        raise BackupError(NO_BACKUP)
    return row["config_text"]


async def _target(key: str, ip: str) -> tuple[int, int] | None:
    """Resolve the backup host and reporting source without changing monitoring links."""
    if not key.startswith("d:") or key == "d:" or not ip:
        return None
    chassis = key.removeprefix("d:")
    rows = await db.get_device_source_candidates(source.PROVIDER, key, ip, chassis)
    if len({r["host_id"] for r in rows}) != 1:
        return None
    # Prefer an explicit link to the appliance itself. A peer imported
    # through it instead needs one unambiguous source pinned to that peer.
    matches = [r for r in rows if r["org_id"] == chassis]
    direct = next(r for r in rows if r["org_ref"] == r["source_org_ref"])
    if direct["org_id"] == chassis or (not matches and not direct["org_id"]):
        return direct["host_id"], direct["org_ref"]
    if len(matches) == 1:
        return matches[0]["host_id"], matches[0]["org_ref"]
    return None


async def _store(host_id: int, org_ref: int, raw: dict, *, method: str, policy_id: int | None) -> DeviceConfig:
    # device_config imports topology through IPAM, which imports this module.
    from netcontrol.routes.device_config import host_lock, store_device_config

    local = [d for d in raw.get("devices") or [] if is_true(d.get("selfDevice"))]
    if len(local) != 1:
        raise BackupError(config.INCOMPLETE)
    device = local[0]
    async with host_lock(host_id):
        if await _target(device_key(device), management_ip(device)) != (host_id, org_ref):
            raise BackupError(NO_SOURCE)
        text = await asyncio.to_thread(config.config_text, raw)
        return await store_device_config(
            host_id, text, "", capture_method=method, policy_id=policy_id, device_type=source.PROVIDER
        )


async def after_collection(org_ref: int, raw: dict) -> None:
    """Reuse the source's read. A failed backup must not discard monitoring data."""
    try:
        device = raw["source"]
        target = await _target(device_key(device), management_ip(device))
        if target and target[1] == org_ref:
            await _store(target[0], org_ref, raw, method="bigip-api", policy_id=None)
    except Exception as exc:  # noqa: BLE001 - no response bodies or configuration in logs
        LOGGER.warning("BIG-IP source %s: backup not stored (%s)", org_ref, type(exc).__name__)


async def backup_host(host: dict, *, policy_id: int, capture_method: str) -> DeviceConfig:
    """Read through the reporting appliance's checked HTTPS client."""
    from netcontrol.routes.meraki_topology import _bigip_client

    if host.get("source_provider") != source.PROVIDER:
        raise BackupError(NO_SOURCE)
    org_ref = host.get("source_org_ref")
    try:
        target = await _target(host.get("source_device_id") or "", host.get("ip_address") or "")
        if not target or target[0] != host["id"]:
            raise BackupError(NO_SOURCE)
        org_ref = target[1]
        async with source_lock(org_ref):
            org = await db.get_meraki_org(org_ref)
            if not org or org.get("provider") != source.PROVIDER:
                raise BackupError(NO_SOURCE)
            chassis = org.get("org_id") or ""
            if chassis and host.get("source_device_id") != f"d:{chassis}":
                raise BackupError(NO_SOURCE)
            password = await db.get_meraki_org_api_key(org_ref)
            if not password:
                raise BackupError("The BIG-IP source has no usable password.")
            async with await _bigip_client(org, password) as client:
                await client.sign_in()
                sections = await collect_extras(client, reads=config.CONFIG_READS)
            raw = {read.key: sections[read.section][read.key] for read in config.CONFIG_READS}
            raw["network"] = sections["network"]
            raw["certificates"] = sections["certificates"]
            source.check_device(self_device(raw["devices"]), chassis)
            return await _store(host["id"], org_ref, raw, method=f"bigip-{capture_method}", policy_id=policy_id)
    except BackupError:
        raise
    except BigIpApiError as exc:
        raise BackupError(source.failure(exc.kind)[1]) from None
    except config.IncompleteConfig:
        raise BackupError(config.INCOMPLETE) from None
    except Exception as exc:  # noqa: BLE001 - policy failures are persisted and returned to users
        LOGGER.warning("BIG-IP source %s: policy backup failed (%s)", org_ref, type(exc).__name__)
        raise BackupError("BIG-IP configuration backup failed. Check the source and collect again.") from None
