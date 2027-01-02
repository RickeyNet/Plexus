"""Read APIC fault instances through the shared vendor feed and source login."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import datetime

import routes.database as db

from netcontrol.integrations import fabric_source
from netcontrol.integrations.cisco_aci import PROVIDER as ACI, collector, faults, source
from netcontrol.integrations.cisco_aci.client import MAX_SECONDS, CiscoAciApiError
from netcontrol.integrations.traffic import store_time
from netcontrol.routes import meraki_topology as topology, vendor_alerts


async def sources() -> list[dict]:
    return [
        org for org in await db.list_meraki_orgs()
        if topology._provider_of(org) == ACI and not topology._is_demo(org)
    ]


async def read_pages(org: dict, cursor: str, max_pages: int) -> AsyncIterator[vendor_alerts.FeedPage]:
    ref = int(org["id"])
    current = await db.get_meraki_org(ref)
    if not current or topology._provider_of(current) != ACI or topology._is_demo(current):
        raise CiscoAciApiError("changed")
    password = await db.get_meraki_org_api_key(ref)
    if not password:
        reason = await db.missing_source_api_key_reason(ref, "No APIC password is stored for this source")
        raise vendor_alerts.FeedError(reason, "no_access", access=True)
    if await db.get_meraki_org(ref) != current:
        raise CiscoAciApiError("changed")
    client = topology.CiscoAciClient(
        current["base_url"], password=password, **fabric_source.sanitize_options(current["options"]),
    )
    async with asyncio.timeout(MAX_SECONDS):
        confirmed, nodes, rows = await collector.collect_faults(client, source.binding(current["options"]))
    await topology._pin_fabric(current, confirmed)
    parents = faults.parent_index(nodes, await db.list_topology_entity_states(ACI, ref))
    scan = uuid.uuid4().hex
    # One complete partition, in bounded database batches. No complete_scopes:
    # even a successful empty read does not confirm that anything cleared.
    for start in range(0, max(1, len(rows)), 500):
        batch = rows[start:start + 500]
        events, uncertain = faults.events(batch, current, parents, scan)
        last = max((e["detail"]["lastTransition"] for e in events), default="")
        yield vendor_alerts.FeedPage(
            alerts=events, records=len(batch), aci_source=current,
            cursor=scan if start + len(batch) == len(rows) else cursor,
            notes=["Some APIC faults have uncertain state or time."] if uncertain else [],
            last_event_at=store_time(datetime.fromisoformat(last)) if last else "",
        )


def describe_error(exc: Exception) -> vendor_alerts.FeedError:
    if isinstance(exc, TimeoutError):
        return vendor_alerts.FeedError("APIC fault read timed out", "unreachable")
    if not isinstance(exc, CiscoAciApiError):
        return vendor_alerts.FeedError("Could not read APIC faults")
    if exc.kind == "too_large":
        return vendor_alerts.FeedError("The APIC fault read exceeded the collection limit. Coverage is incomplete.")
    reason, text = source.failure(exc.kind, exc.read)
    if reason in ("password", "permission", "certificate", "identity", "address"):
        return vendor_alerts.FeedError(text, "no_access", access=True)
    if exc.kind in ("busy", "rate_limit"):
        return vendor_alerts.FeedError(text, "rate_limited")
    return vendor_alerts.FeedError(text)


PROVIDER = vendor_alerts.FeedProvider(
    provider=ACI, label="Cisco ACI", feed="faults", list_sources=sources, read_pages=read_pages,
    describe_error=describe_error, description="APIC faults stay open until APIC reports a clear.",
    defaults={"interval_seconds": 900, "security_events": False}, current_state=True,
    tracker_recovery=False, lease_seconds=900,
)
vendor_alerts.register(PROVIDER)
