"""Network outages from ThousandEyes Internet Insights.

One question, ``POST /internet-insights/outages/filter`` of API v7, for the
outages of the last days, with the customer's own bearer token and license.
The filter takes no network number (only network names), so every network's
outages come back and ``netcontrol.outage_sources`` picks out the ones it
needs. The format is that of ThousandEyes' API reference.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

from netcontrol.integrations.outage_reports import Reported, SourceError, request_json
from netcontrol.integrations.traffic import parse_time

URL = "https://api.thousandeyes.com/v7/internet-insights/outages/filter"
# How far back is asked; an outage that began earlier may not be listed.
WINDOW = "7d"


def _moment(item: dict, edge: str) -> datetime | None:
    """``startDate`` or ``endDate``, or else the same time in epoch seconds
    (``startRoundId``, ``endRoundId``)."""
    at = parse_time(item.get(f"{edge}Date"))
    seconds = item.get(f"{edge}RoundId")
    if at is None and isinstance(seconds, int) and seconds > 0:
        try:
            return datetime.fromtimestamp(seconds, UTC)
        except (OverflowError, OSError, ValueError):
            return None
    return at


def _reported(item: Any) -> Reported | None:
    """A network outage of the list, or ``None``. The list holds application
    outages too: those name an application, not a network number."""
    if not isinstance(item, dict) or item.get("name") or str(item.get("type") or "").lower() == "app":
        return None
    asn = item.get("asn")
    start = _moment(item, "start")
    if not isinstance(asn, int) or start is None:
        return None
    return Reported("outage", start, _moment(item, "end"), (asn,))


async def known_outages(
    token: str,
    *,
    asn: int | None = None,
    country: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[Reported]:
    """Every listed network outage. ``asn`` and ``country`` are not sent: the
    list cannot be asked by either. Raises :class:`SourceError`; an account
    without the license is "refused"."""
    body = await request_json(
        "POST",
        URL,
        token,
        json={"window": WINDOW, "outageScope": "all"},
        accept="application/hal+json, application/json",
        reset_header="x-organization-rate-limit-reset",
        transport=transport,
    )
    outages = body.get("outages", []) if isinstance(body, dict) else None
    if not isinstance(outages, list):
        raise SourceError("unavailable")
    return [found for found in map(_reported, outages) if found is not None]
