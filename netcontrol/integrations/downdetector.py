"""User reports about an ISP, from Downdetector's Enterprise API (v2).

Two questions, with the customer's own bearer token: which company of a
country goes by the ISP's name (``GET /companies/search``), and that company's
status (``GET /companies/{id}``). ``netcontrol.outage_sources`` decides which
ISPs are asked about and says what a spike means for an alert.

A company has a name, not a network number, so only one company whose name is
the ISP's counts: with none, or more than one, there is nothing to say. The
reports cover a whole country. The format was not confirmed against the
service, so an answer that cannot be read is no answer, never "no spike".
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

import httpx

from netcontrol.integrations.outage_reports import SourceError, request_json
from netcontrol.regional_outage import isp_name, isp_search_name

BASE = "https://downdetectorapi.com/v2"
# The statuses the service gives a company; only the last is a spike.
STATUSES = ("success", "warning", "danger")
_PAGE_SIZE = 100


async def _get(token: str, path: str, params: dict, transport: httpx.AsyncBaseTransport | None) -> tuple[Any, bool]:
    """The answer, and whether the list goes on to another page."""
    headers: dict[str, str] = {}
    body = await request_json(
        "GET", f"{BASE}{path}?{urlencode(params)}", token, response_headers=headers, transport=transport
    )
    return body, bool(headers.get("x-page-next"))


async def reported_spike(
    token: str,
    *,
    isp: str = "",
    country: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """The name of the company of ``country`` that goes by ``isp`` when user
    reports about it are spiking now; "" when they are not, or when not exactly
    one company goes by that name. Without ``isp`` only the search is asked, to
    try the key. Raises :class:`SourceError`."""
    params: dict[str, Any] = {"country": country, "fields": "id,name,country_iso", "page_size": _PAGE_SIZE}
    if isp:
        params["name"] = isp_search_name(isp)
    else:
        params["page_size"] = 1
    companies, more = await _get(token, "/companies/search", params, transport)
    if not isinstance(companies, list) or not all(
        isinstance(c, dict) and isinstance(c.get("name"), str) and str(c.get("id")).isdigit() for c in companies
    ):
        raise SourceError("unavailable")
    wanted = isp_name(isp)
    fits = [
        c
        for c in companies
        if isp_name(c["name"]) == wanted and str(c.get("country_iso") or country).upper() == country
    ]
    # With more pages, another company of that name may be on one of them.
    if not wanted or more or len(fits) != 1:
        return ""
    company, _ = await _get(token, f"/companies/{fits[0]['id']}", {"fields": "id,status"}, transport)
    status = str(company.get("status")).lower() if isinstance(company, dict) else None
    if status not in STATUSES:
        raise SourceError("unavailable")
    return " ".join(fits[0]["name"].split())[:100] if status == STATUSES[-1] else ""
