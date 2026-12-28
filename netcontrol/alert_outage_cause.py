"""The likely outage cause an availability alert carries.

``causes`` is asked by the availability tracker
(``netcontrol.routes.topology_availability``) about the entities whose down
alert it is about to raise. A provider takes part by having a reader of its
stored snapshot in ``_reader``; the rules that pick the cause
(``netcontrol.outage_cause``) are the same for every provider.

A Meraki site has no availability entity of its own: when it goes dark, the
alert is that of its appliance, and the uplinks are held behind it. So the
down alert of an appliance gets the site's cause, unless another appliance of
the site still works (a standby pair: the site is not down). Other devices get
none.

It only adds to an alert: it never raises, and it gives up after
``BUDGET_SECONDS`` so that alerts are not held up. An entity it could not
decide in time, or at all, is left out and alerts as it would without it.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from netcontrol.integrations.availability import node_state
from netcontrol.integrations.traffic import parse_time
from netcontrol.outage_cause import likely_cause
from netcontrol.telemetry import configure_logging
from netcontrol.wan_facts import SiteWan

LOGGER = configure_logging("plexus.alert_outage_cause")

ENTITY_TYPES = ("site", "uplink", "device")
# For all the causes of one collection together.
BUDGET_SECONDS = 5.0

Reader = Callable[[int, dict, str], Awaitable[SiteWan | None]]


def _reader(provider: str) -> Reader | None:
    """What reads a site's WAN record from a snapshot of ``provider``."""
    if provider == "meraki":
        from netcontrol.integrations.meraki.wan_facts import read_site_wan_facts

        return read_site_wan_facts
    return None


def _site_id(t: dict, snapshot: dict) -> str | None:
    """The site whose cause the down alert of ``t`` takes, if any."""
    if t["entity_type"] == "site":
        return str(t["entity_id"])
    # An uplink's id is "uplink:<wan node>>d:<serial>:<port>", a device's "d:<serial>".
    entity_id = str(t["entity_id"])
    if t["entity_type"] == "uplink":
        found = re.search(r">(d:[^:#]+)", entity_id)
        entity_id = found[1] if found else ""
    nodes = snapshot.get("nodes") or []
    node = next((n for n in nodes if n.get("id") == entity_id), None)
    if not node or not node.get("site"):
        return None
    if t["entity_type"] == "device":
        # A snapshot that does not show it down is older than the outage.
        if node.get("kind") != "appliance" or node_state(node.get("status")) != "down":
            return None
        if any(
            n.get("kind") == "appliance"
            and n.get("site") == node["site"]
            and node_state(n.get("status")) in ("up", "degraded")
            for n in nodes
        ):
            return None
    return str(node["site"])


async def causes(
    transitions: list[dict], snapshot: dict, *, now: str | None = None, lost_now: bool = True
) -> dict[tuple[str, str], dict[str, Any]]:
    """``{(entity_type, entity_id): {"cause", "confidence", "evidence"}}`` of
    the sites, uplinks and Meraki appliances among ``transitions`` that are
    down.

    ``lost_now``: ``snapshot`` is the reading that found them down, so its
    time is when the connection was lost; otherwise that time is not known.
    A transition with ``was_behind`` went down earlier, so it is not either."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + BUDGET_SECONDS
    sites: dict[tuple[str, int, str, bool], dict[str, Any] | None] = {}
    for t in transitions:
        try:
            state = t.get("new_state") or t.get("state")
            if t.get("entity_type") not in ENTITY_TYPES or state != "down":
                continue
            reader = _reader(str(t.get("provider") or ""))
            site_id = _site_id(t, snapshot) if reader else None
            if reader is None or site_id is None:
                continue
            fresh = lost_now and "was_behind" not in t
            key = (str(t["provider"]), int(t["org_ref"]), site_id, fresh)
            if key not in sites:
                left = deadline - loop.time()
                if left <= 0:
                    LOGGER.warning("outage cause: out of time, alerts go out without one")
                    break
                sites[key] = None  # a site that fails is not tried again
                facts = await asyncio.wait_for(reader(key[1], snapshot, site_id), left)
                if facts is not None:
                    lost_at = parse_time(facts.observed_at) if fresh else None
                    at = parse_time(now) or datetime.now(UTC)
                    sites[key] = asdict(likely_cause(facts, now=at, lost_at=lost_at))
            if cause := sites[key]:
                found[(t["entity_type"], t["entity_id"])] = cause
        except Exception as exc:  # noqa: BLE001 - a cause must never cost an alert
            LOGGER.warning("outage cause: %s not decided: %s", t.get("entity_id"), type(exc).__name__)
    return found
