"""The likely cause of a site outage, on the host down alert of an inventory
host of any vendor.

``netcontrol.routes.monitoring`` asks about the hosts that are a root cause
(a host only unreachable behind another is never asked about). A cause is
given when the host's site is dark (``netcontrol.inventory_sites``): from the
circuits that end there, the other sites of the same ISP
(``netcontrol.regional_outage``) and UPS on-battery alerts, picked by the
same rules as for every integration (``netcontrol.outage_cause``). A host
with no site gets none, and nothing is polled for it.

The text of an alert is read by those who may see its host's group, so it
names no host outside that group.

Nothing here raises: without it an alert goes out as it would have.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Collection
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol import inventory_sites, site_wan_links
from netcontrol.integrations.apc.snmp import ALERT_ON_BATTERY
from netcontrol.integrations.traffic import parse_time, store_time
from netcontrol.outage_cause import (
    POWER,
    POWER_AFTER,
    POWER_BEFORE,
    REGIONAL,
    keep_earlier,
    likely_cause,
)
from netcontrol.regional_outage import WINDOW
from netcontrol.telemetry import configure_logging
from netcontrol.wan_facts import PowerSignal, RegionalOutage, SiteWan, WanUplink

LOGGER = configure_logging("plexus.host_outage_cause")

BUDGET_SECONDS = 5.0


def alert_key(host_id: int) -> str:
    """The dedup key of a host's down alert."""
    return f"{int(host_id)}:host_down:status"


def _uplinks(site: inventory_sites.Site) -> list[WanUplink]:
    seen: Counter[str] = Counter()
    out = []
    for _, provider in sorted(site.circuits.items()):
        seen[provider] += 1
        number = f" {seen[provider]}" if seen[provider] > 1 else ""
        out.append(WanUplink(device="site", name=f"the {provider} circuit{number}", isp=provider, isp_source="circuit"))
    return out


def _power(site: inventory_sites.Site, group_id: Any, alerts: list[dict], lost_at: datetime) -> list[PowerSignal]:
    """The UPS on-battery alerts of the site that were not over when it went
    dark, timed by the last reading up to then."""
    out = []
    for alert in alerts:
        host = site.hosts.get(int(alert["host_id"]))
        created, seen = parse_time(alert["created_at"]), parse_time(alert["last_seen_at"])
        cleared = parse_time(alert["cleared_at"])
        if host is None or created is None or seen is None:
            continue
        if created > lost_at + POWER_AFTER or (cleared is not None and cleared < lost_at):
            continue
        name = host.hostname if host.group_id == group_id else "A UPS at the site"
        out.append(PowerSignal(name, "on_battery", store_time(max(created, min(seen, lost_at)))))
    return out


async def _causes(host_ids: Collection[int], moment: datetime) -> dict[int, dict]:
    sites = await inventory_sites.load(sorted(host_ids))
    dark: dict[int, tuple[inventory_sites.Site, datetime]] = {}
    for site in sites.values():
        if (lost_at := site.lost_at()) is not None:
            dark.update({h: (site, lost_at) for h in site.hosts if h in host_ids and site.hosts[h].state == "down"})
    if not dark:
        return {}
    alerts = await db.list_host_power_alerts(
        {h for site, _ in dark.values() for h in site.hosts},
        (ALERT_ON_BATTERY,),
        store_time(min(lost for _, lost in dark.values()) - POWER_BEFORE),
    )
    idents = {
        host_id: site.covered or {(inventory_sites.PROVIDER, 0, "site", str(site.id))}
        for host_id, (site, _) in dark.items()
    }
    regional = await site_wan_links.outages_of(
        {
            i
            for host_id, found in idents.items()
            if dark[host_id][0].circuits or dark[host_id][0].covered
            for i in found
        },
        moment,
    )
    out: dict[int, dict] = {}
    for host_id, (site, lost_at) in dark.items():
        facts = SiteWan(
            site_id=str(site.id),
            name=site.name,
            uplinks=_uplinks(site),
            tunnels=[],
            address=site.address or None,
            observed_at=store_time(moment),
            power=_power(site, site.hosts[host_id].group_id, alerts, lost_at),
            regional=next((regional[i] for i in sorted(idents[host_id]) if i in regional), None),
        )
        found = likely_cause(facts, now=moment, lost_at=lost_at if site.certain() else None)
        found.evidence.insert(0, "No polled device at the host's site answers.")
        out[host_id] = asdict(found)
    return out


async def causes(host_ids: Collection[int], *, now: datetime | None = None) -> dict[int, dict]:
    """``{host_id: {"cause", "confidence", "evidence", "regional"}}`` of
    these down hosts whose site is dark."""
    if not host_ids:
        return {}
    try:
        return await asyncio.wait_for(_causes(set(host_ids), now or datetime.now(UTC)), BUDGET_SECONDS)
    except Exception as exc:  # noqa: BLE001 - a cause must never cost an alert
        LOGGER.warning("host outage cause: not decided: %s", type(exc).__name__)
        return {}


async def refresh(down_since: dict[int, Any], *, now: datetime | None = None) -> int:
    """Bring the open down alerts of these hosts up to date, without a notice:
    one raised before its whole site was down gets its cause, and one that
    other sites of the ISP have joined says so. Only for hosts down within the
    last ``WINDOW``. Returns how many alerts changed."""
    moment = now or datetime.now(UTC)
    recent = [h for h, since in down_since.items() if (at := parse_time(since)) is not None and moment - at <= WINDOW]
    if not recent:
        return 0
    try:
        by_key = {alert_key(h): h for h in recent}
        alerts = {
            by_key[str(a["dedup_key"])]: a
            for a in await db.list_open_alert_causes(by_key)
            if _said(a["outage_cause"]) != POWER
        }
        found = await causes(list(alerts), now=moment)
        changed = {}
        for host_id, cause in found.items():
            stored = alerts[host_id]["outage_cause"]
            grown = cause["cause"] == REGIONAL and site_wan_links.grown(stored, RegionalOutage(**cause["regional"]))
            if not stored or grown:
                changed[int(alerts[host_id]["id"])] = json.dumps(keep_earlier(stored, cause))
        await db.set_alert_causes(changed)
        return len(changed)
    except Exception as exc:  # noqa: BLE001 - the alerts stay as they are
        LOGGER.warning("host outage cause: open alerts not updated: %s", type(exc).__name__)
        return 0


def _said(stored: str | None) -> str | None:
    try:
        return json.loads(stored or "{}").get("cause")
    except AttributeError, ValueError:
        return None
