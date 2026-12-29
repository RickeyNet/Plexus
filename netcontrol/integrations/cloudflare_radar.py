"""Known outages and traffic anomalies from Cloudflare Radar.

One question, about one network number or one country, with the customer's
own API token (permission "Radar Read"). ``netcontrol.outage_sources`` decides
what is asked, caches the answers and says what they mean for an alert.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from netcontrol.integrations.traffic import parse_time
from netcontrol.routes import outbound_http

BASE_URL = "https://api.cloudflare.com/client/v4/radar"
_TIMEOUT_SECONDS = 10.0
# How far back Radar is asked; an outage that began earlier is not looked for.
DATE_RANGE = "7d"


@dataclass(frozen=True)
class Reported:
    """An outage or traffic anomaly Radar knows of. ``asns`` is empty for one
    of a whole country."""

    # "outage" or "traffic anomaly".
    kind: str
    start: datetime
    # ``None``: still going on.
    end: datetime | None
    asns: tuple[int, ...] = ()
    # Radar names a power cut as the cause.
    power: bool = False
    nationwide: bool = False


class SourceError(Exception):
    """No answer. ``reason`` is "refused", "rate_limited" or "unavailable"."""

    def __init__(self, reason: str, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


async def _get(path: str, token: str, params: dict[str, str], transport: httpx.AsyncBaseTransport | None) -> dict:
    url = str(httpx.URL(f"{BASE_URL}{path}", params=params))
    try:
        response = await outbound_http.send_request(
            "GET",
            url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout_s=_TIMEOUT_SECONDS,
            total_timeout_s=_TIMEOUT_SECONDS,
            transport=transport,
        )
    except (httpx.HTTPError, outbound_http.OutboundRequestError, OSError) as exc:
        raise SourceError("unavailable") from exc
    if response.status_code in (401, 403):
        raise SourceError("refused")
    if response.status_code == 429:
        try:
            wait = float(response.headers.get("retry-after", ""))
        except ValueError:
            wait = None
        raise SourceError("rate_limited", wait)
    if response.status_code != 200:
        raise SourceError("unavailable")
    try:
        body = response.json()
        result = body["result"]
    except (ValueError, KeyError, TypeError) as exc:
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
    return Reported(
        kind,
        start,
        parse_time(item.get("endDate")),
        asns,
        power=outage.get("outageCause") == "POWER_OUTAGE",
        nationwide=outage.get("outageType") == "NATIONWIDE",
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
