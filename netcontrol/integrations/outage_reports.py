"""What the outside outage sources share: a reported outage, "no answer" and
one guarded request. ``netcontrol.outage_sources`` uses them."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from netcontrol.routes import outbound_http

_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class Reported:
    """An outage or traffic anomaly a source knows of. ``asns`` is empty for
    one of a whole country."""

    # "outage" or "traffic anomaly".
    kind: str
    start: datetime
    # ``None``: still going on.
    end: datetime | None
    asns: tuple[int, ...] = ()
    # The source names a power cut as the cause.
    power: bool = False
    nationwide: bool = False
    # The part of the country or network the source limits it to, in its words.
    scope: str = ""


class SourceError(Exception):
    """No answer. ``reason`` is "refused", "rate_limited" or "unavailable"."""

    def __init__(self, reason: str, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


def _seconds(value: str | None) -> float | None:
    try:
        return float(value or "")
    except ValueError:
        return None


async def request_json(
    method: str,
    url: str,
    token: str,
    *,
    json: Any = None,
    accept: str = "application/json",
    reset_header: str = "",
    response_headers: dict[str, str] | None = None,
    timeout_s: float = _TIMEOUT_SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Any:
    """The JSON a source answers with. A rate limit says how long to wait in
    ``retry-after``, or else in ``reset_header`` as the epoch time it ends.
    ``response_headers`` is filled with the headers of an answer, names in
    lower case. Raises :class:`SourceError`."""
    try:
        response = await outbound_http.send_request(
            method,
            url,
            json=json,
            headers={"Authorization": f"Bearer {token}", "Accept": accept},
            timeout_s=timeout_s,
            total_timeout_s=timeout_s,
            transport=transport,
        )
    except (httpx.HTTPError, outbound_http.OutboundRequestError, OSError) as exc:
        raise SourceError("unavailable") from exc
    if response.status_code in (401, 403):
        raise SourceError("refused")
    if response.status_code == 429:
        wait = _seconds(response.headers.get("retry-after"))
        if wait is None and reset_header:
            reset = _seconds(response.headers.get(reset_header))
            wait = None if reset is None else max(reset - time.time(), 0)
        raise SourceError("rate_limited", wait)
    if response.status_code != 200:
        raise SourceError("unavailable")
    if response_headers is not None:
        response_headers.update(response.headers)
    try:
        return response.json()
    except ValueError as exc:
        raise SourceError("unavailable") from exc
