"""Power outages around a point, from PowerOutage.us (API v2).

One question, ``POST /geojson/at-point``: whether each of up to
``MAX_POINTS`` points is inside an active power outage, with the customer's
own API key. ``netcontrol.outage_sources`` decides which points are asked and
says what the answer means for an alert.

Only the yes or no of each point is read and kept. The names of the lists
around it are not confirmed, so they are read tolerantly; an answer that
cannot be read is no answer, never "no outage". A "no" is not proof the power
is on (not every utility shares where its outages are), so nothing may be
concluded from one.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import httpx

from netcontrol.integrations.outage_reports import SourceError, request_json

URL = "https://poweroutage.us/api/v2/geojson/at-point"
MAX_POINTS = 100
# The service's limit is 10 requests in 10 seconds.
MAX_REQUESTS = 10
_TIMEOUT_SECONDS = 30.0


def _results(body: Any) -> list:
    """The one list of results: the answer itself, or the only list in it."""
    if isinstance(body, dict):
        lists = [value for value in body.values() if isinstance(value, list)]
        body = lists[0] if len(lists) == 1 else None
    if not isinstance(body, list):
        raise SourceError("unavailable")
    return body


async def outages_at(
    token: str,
    points: Sequence[tuple[float, float]],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[bool]:
    """Whether each of ``points`` (latitude, longitude; at most
    ``MAX_POINTS``) is inside an active outage, in their order. Raises
    :class:`SourceError`."""
    body = await request_json(
        "POST",
        URL,
        token,
        json={"points": [{"lat": lat, "lon": lon} for lat, lon in points]},
        timeout_s=_TIMEOUT_SECONDS,
        transport=transport,
    )
    found = [item.get("outageAtPoint") if isinstance(item, dict) else None for item in _results(body)]
    answers = [value for value in found if isinstance(value, bool)]
    if not len(answers) == len(found) == len(points):
        raise SourceError("unavailable")
    return answers
