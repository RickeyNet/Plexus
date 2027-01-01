"""Read Catalyst SD-WAN Manager alarm windows through the shared vendor feed."""

from __future__ import annotations

import asyncio
import json
from bisect import bisect_right
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from functools import partial

import routes.database as db

from netcontrol.integrations.cisco_sdwan import alarms, collector, source
from netcontrol.integrations.cisco_sdwan.client import DATASET_SECONDS, CiscoSdwanApiError, CiscoSdwanClient
from netcontrol.integrations.traffic import parse_time, store_time
from netcontrol.routes import meraki_topology as topology, vendor_alerts
from netcontrol.routes.cloud_alert_feeds import load_state

_OVERLAP = timedelta(minutes=5)
_LOOKBACK = timedelta(days=1)
_DETAIL_LIMIT = 25


async def sources() -> list[dict]:
    return [
        org for org in await db.list_meraki_orgs()
        if topology._provider_of(org) == source.PROVIDER and not topology._is_demo(org)
    ]


async def _recheck(
    client: CiscoSdwanClient, ref: int, rows: list[dict], after: str, notes: list[str],
) -> str:
    """Rotate through open alarms outside this window, including past a missing UUID."""
    prefix = f"{source.PROVIDER}:{ref}:"
    stored = await db.list_open_vendor_alert_keys(source.PROVIDER, prefix)
    pending = sorted({key.removeprefix(prefix) for key in stored} - {row["uuid"] for row in rows})
    offset = bisect_right(pending, after)
    batch = (pending[offset:] + pending[:offset])[:_DETAIL_LIMIT]
    if len(pending) > len(batch):
        notes.append(f"{len(pending) - len(batch)} older alarms await another poll")
    for uid in batch:
        after = uid
        try:
            rows.append(await client.dataset(partial(collector.alarm_detail, client, uid)))
        except CiscoSdwanApiError as exc:
            if exc.stop or exc.kind not in ("invalid", "http", "refused"):
                raise
            notes.append("Some older alarms could not be checked and remain open")
            if exc.kind == "refused":
                break
    return after


async def _poll(org: dict, cursor: str) -> vendor_alerts.FeedPage:
    ref = int(org["id"])
    password = await db.get_meraki_org_api_key(ref)
    if not password:
        reason = await db.missing_source_api_key_reason(ref, "No Manager password is stored for this source")
        raise vendor_alerts.FeedError(reason, "no_access", access=True)
    binding = source.binding(org["options"])
    client = await topology._sdwan_client(org, password)
    if binding and binding["address"] != client.base_url:
        raise CiscoSdwanApiError("Manager origin changed", "binding")
    state = load_state(cursor)
    notes: list[str] = []
    async with client.session():
        devices, confirmed = await client.dataset(partial(collector.alarm_inventory, client, binding))
        now = datetime.now(UTC).replace(microsecond=0)
        through = parse_time(state.get("through"))
        if through and through > now:
            raise vendor_alerts.FeedError("The last Manager alarm read is ahead of the server clock")
        start = (through - _OVERLAP) if through else now - _LOOKBACK
        end = min(start + _LOOKBACK, now)
        rows, end = await client.dataset(partial(collector.alarm_window, client, start, end))
        if through and end <= through and end < now:
            # The overlap itself is too dense. Retry the unprocessed range.
            rows, end = await client.dataset(partial(collector.alarm_window, client, through, min(through + _LOOKBACK, now)))
        if end < now:
            notes.append(f"Catching up on Manager alarms; read through {store_time(end)} UTC")
        after = await _recheck(client, ref, rows, str(state.get("after") or ""), notes)

    if await db.get_meraki_org(ref) != org:
        raise CiscoSdwanApiError("Source changed", "changed")
    await topology._pin_fabric(org, confirmed)
    # A live IP match alone cannot assign a historical alarm to a host.
    # Match its start against confirmed periods for this UUID and IP.
    for tracked in await db.list_topology_entity_states(source.PROVIDER, ref, "device"):
        history = tracked["meta"].get("sdwan_quality", {})
        device = devices.get(history.get("system_ip"))
        if device and device["id"] == tracked["entity_id"] and tracked.get("first_seen"):
            device["ownership_windows"] = alarms.ownership_windows(tracked)
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    events = [event for row in rows if (event := alarms.event(row, org, devices, now_ms))]
    if len(events) != len(rows):
        notes.append("Ignored Manager alarms with uncertain state or time")
    # Only one pipeline page, after the *entire* scroll. The durable cursor
    # is a UTC boundary, never a session's scroll ID. No complete_scopes:
    # omission from an entry-time window says nothing about recovery.
    return vendor_alerts.FeedPage(
        cursor=json.dumps({"through": store_time(end), "after": after}),
        alerts=events, records=len(rows), notes=notes,
        last_event_at=max((e["resolved_at"] or e["started_at"] for e in events), default=""),
    )


async def read_pages(org: dict, cursor: str, max_pages: int) -> AsyncIterator[vendor_alerts.FeedPage]:
    current = await db.get_meraki_org(int(org["id"]))
    if not current or topology._provider_of(current) != source.PROVIDER or topology._is_demo(current):
        raise CiscoSdwanApiError("Source changed", "changed")
    # Bound lock wait, session and reads together within the vendor feed lease.
    async with asyncio.timeout(DATASET_SECONDS):
        page = await _poll(current, cursor)
    yield page


def describe_error(exc: Exception) -> vendor_alerts.FeedError:
    if isinstance(exc, TimeoutError):
        return vendor_alerts.FeedError("Manager alarm read timed out", "unreachable")
    if not isinstance(exc, CiscoSdwanApiError):
        return vendor_alerts.FeedError("Could not read Manager alarms")
    if exc.kind == "dense":
        return vendor_alerts.FeedError("Too many Manager alarms in one second; the feed could not advance")
    text = source.read_message(exc.read or "alarms", exc.kind)
    if exc.kind in ("connection", "timeout"):
        return vendor_alerts.FeedError(text, "unreachable")
    if exc.kind == "rate_limit":
        return vendor_alerts.FeedError(text, "rate_limited")
    if exc.kind in ("login", "expired", "refused", "guard", "certificate", "binding", "invisible"):
        return vendor_alerts.FeedError(text, "no_access", access=True)
    return vendor_alerts.FeedError(text)


PROVIDER = vendor_alerts.FeedProvider(
    provider=source.PROVIDER, label="Cisco Catalyst SD-WAN", feed="alarms",
    list_sources=sources, read_pages=read_pages, describe_error=describe_error,
    description="Manager alarms, closed only when Manager reports a clear.",
    defaults={"interval_seconds": 300, "security_events": False}, tracker_recovery=False, backfills=True,
)
vendor_alerts.register(PROVIDER)
