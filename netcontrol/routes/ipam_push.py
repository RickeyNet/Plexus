"""ipam_push.py -- Push inventory host IP allocations to external IPAM sources.

A source with a Sync Scope is never sent an address outside the range it
covers (``source_ranges``, shared with reconciliation): its ``within``
ranges, or its synced prefixes when the scope names a site, tenant, VRF,
section or network view.
"""

from __future__ import annotations

import routes.database as db

from netcontrol.ipam_scope import holds, parse_sync_scope, scope_ranges
from netcontrol.prefix_index import Network, PrefixIndex
from netcontrol.routes.ipam_adapters import IpamAdapterError, is_collection_fed, push_allocation_to_provider
from netcontrol.sync.transport import canonical_address
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.ipam.push")


async def source_ranges(source: dict) -> PrefixIndex[Network] | None:
    """The addresses ``source`` covers: ``None`` (every address) without a
    Sync Scope; its ``within`` ranges when that is all its scope says; else
    the prefixes of its last sync. ``ValueError`` for a scope that does not
    parse (one stored before scopes were checked)."""
    scope = parse_sync_scope(source.get("provider"), source.get("sync_scope"))
    if scope.is_empty or not scope.filters:
        return scope_ranges(scope, ())
    records = await db.list_ipam_prefix_records(source_id=int(source.get("id") or 0))
    return scope_ranges(scope, (str(record.get("subnet") or "") for record in records))


def _normalize_host_ip(ip_address: str) -> str:
    try:
        return canonical_address(ip_address)
    except ValueError:
        return ""


async def push_inventory_host_allocation(
    *,
    hostname: str,
    ip_address: str,
    source_hint: str = "inventory",
) -> dict:
    """Best-effort push of host allocation details to enabled external IPAM sources.

    A source whose Sync Scope does not cover the address is skipped
    (``skipped``). Returns a summary dictionary and never raises provider
    failures to callers.
    """
    address = _normalize_host_ip(ip_address)
    if not address:
        return {"attempted": 0, "pushed": 0, "failed": 0, "skipped": 0}

    try:
        sources = await db.list_ipam_sources(enabled_only=True)
    except Exception as exc:  # pragma: no cover - defensive logging
        LOGGER.warning(
            "IPAM push skipped: failed to list sources for host_ip=%s error=%s",
            address,
            type(exc).__name__,
        )
        return {"attempted": 0, "pushed": 0, "failed": 1, "skipped": 0}
    push_sources = [
        src
        for src in sources
        if src.get("provider") != "plexus" and not is_collection_fed(src.get("provider")) and src.get("push_enabled")
    ]

    attempted = 0
    pushed = 0
    failed = 0
    skipped = 0
    for src in push_sources:
        source_id = int(src.get("id") or 0)
        if source_id <= 0:
            continue
        try:
            in_scope = holds(await source_ranges(src), address)
        except ValueError:
            # A stored scope that does not parse: its range is unknown.
            in_scope = False
        except Exception as exc:  # pragma: no cover - defensive logging
            failed += 1
            LOGGER.warning("IPAM push skipped: source_id=%s range lookup failed: %s", source_id, type(exc).__name__)
            continue
        if not in_scope:
            skipped += 1
            LOGGER.info("IPAM push skipped: source_id=%s host_ip=%s is outside its Sync Scope", source_id, address)
            continue
        attempted += 1
        try:
            auth_config = await db.get_ipam_source_auth_config(source_id)
            description = f"Synced from Plexus ({source_hint})"
            await push_allocation_to_provider(
                src,
                auth_config,
                address=address,
                dns_name=str(hostname or "").strip(),
                description=description,
            )
            pushed += 1
        except IpamAdapterError as exc:
            failed += 1
            LOGGER.warning(
                "IPAM push adapter error: source_id=%s provider=%s host_ip=%s reason=%s",
                source_id,
                src.get("provider"),
                address,
                exc,
            )
        except Exception as exc:  # pragma: no cover - defensive logging
            failed += 1
            LOGGER.warning(
                "IPAM push failed: source_id=%s provider=%s host_ip=%s error=%s",
                source_id,
                src.get("provider"),
                address,
                type(exc).__name__,
            )

    return {"attempted": attempted, "pushed": pushed, "failed": failed, "skipped": skipped}
