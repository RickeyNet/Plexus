"""Known outages and traffic anomalies from Cloudflare Radar.

One question, about one network number or one country, with the customer's
own API token (permission "Radar Read"). ``netcontrol.outage_sources`` decides
what is asked, caches the answers and says what they mean for an alert.
"""

from __future__ import annotations

from typing import Any

import httpx

from netcontrol.integrations.outage_reports import Reported, SourceError, request_json
from netcontrol.integrations.traffic import parse_time

BASE_URL = "https://api.cloudflare.com/client/v4/radar"
# How far back Radar is asked; an outage that began earlier is not looked for.
DATE_RANGE = "7d"


async def _get(path: str, token: str, params: dict[str, str], transport: httpx.AsyncBaseTransport | None) -> dict:
    url = str(httpx.URL(f"{BASE_URL}{path}", params=params))
    body = await request_json("GET", url, token, transport=transport)
    try:
        result = body["result"]
    except (KeyError, TypeError) as exc:
        raise SourceError("unavailable") from exc
    if not body.get("success") or not isinstance(result, dict):
        raise SourceError("unavailable")
    return result


def _numbers(values: Any) -> tuple[int, ...]:
    """The network numbers in ``values``. Radar gives an outage's as numbers
    and a traffic anomaly's as text."""
    return tuple(int(v) for v in values or () if str(v).isascii() and str(v).isdigit())


def _reported(kind: str, item: Any, asns: tuple[int, ...]) -> Reported | None:
    start = parse_time(item.get("startDate"))
    if not start:
        return None
    # Only a published outage has this: its cause and how much it covers.
    outage = item.get("outage") or {}
    scope = item.get("scope")
    return Reported(
        kind,
        start,
        parse_time(item.get("endDate")),
        asns,
        power=outage.get("outageCause") == "POWER_OUTAGE",
        nationwide=outage.get("outageType") == "NATIONWIDE",
        # Free text that goes on an alert: one line, and not a long one.
        scope=" ".join(scope.split())[:200] if isinstance(scope, str) else "",
    )


async def known_outages(
    token: str,
    *,
    asn: int | None = None,
    country: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[Reported]:
    """What Radar reports about a network (``asn``) or a whole ``country``
    (two letters). Of a country, only what is not tied to single networks is
    returned: an outage of one ISP says nothing about another in the same
    country. Raises :class:`SourceError`."""
    params = {"dateRange": DATE_RANGE, "limit": "100", "format": "json"}
    params.update({"asn": str(asn)} if asn else {"location": str(country)})
    outages = await _get("/annotations/outages", token, params, transport)
    anomalies = await _get("/traffic_anomalies", token, {**params, "status": "VERIFIED"}, transport)
    found: list[Reported | None] = []
    try:
        for item in outages.get("annotations") or []:
            asns = _numbers(item.get("asns"))
            if str(item.get("eventType") or "OUTAGE").upper() == "OUTAGE" and (asn in asns if asn else not asns):
                found.append(_reported("outage", item, asns))
        for item in anomalies.get("trafficAnomalies") or []:
            asns = _numbers([(item.get("asnDetails") or {}).get("asn")])
            if asn in asns if asn else not asns and str(item.get("type") or "").upper() == "LOCATION":
                found.append(_reported("traffic anomaly", item, asns))
    except (AttributeError, TypeError) as exc:
        raise SourceError("unavailable") from exc
    return [item for item in found if item is not None]
