"""Outside outage sources: whether an ISP or a country has a known outage,
users are reporting trouble with an ISP, or there is a power outage around a
site.

Each source is off until an administrator turns it on with the customer's own
API key (``netcontrol.routes.outage_sources``), stored encrypted
(``routes.db.users.AUTH_SETTING_SECRET_PATHS``): Cloudflare Radar, and
ThousandEyes, PowerOutage.us and Downdetector for customers who subscribe to
them. A source is one entry of
:data:`SOURCES`: what the settings page says about it and how it is asked, so
another needs no page of its own.

After the availability tracker has stored its alerts it calls :func:`start`,
which looks at the open alerts of links that are down, asks once per network
number and once per country (never per site), or once for a source that only
lists every outage (a source of power outages is asked about the coordinates
of the sites instead, many in one request; a source of user reports about the
name of each ISP and its country), and adds what a source reports to
the alert's outage cause. It runs on its own, so a source that is
slow, refuses or limits its callers delays and changes nothing else. Answers are
kept for ``CACHE_SECONDS``; no answer is kept as long, and a refused key or a
rate limit leaves the source alone for a while.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import httpx
import routes.database as db

from netcontrol import site_wan_links
from netcontrol.client_cache import fingerprint
from netcontrol.integrations import cloudflare_radar, downdetector, poweroutage_us, thousandeyes
from netcontrol.integrations.outage_reports import Reported, SourceError
from netcontrol.integrations.traffic import parse_time
from netcontrol.outage_cause import (
    CONFIDENCES,
    DEGRADATION,
    ISP_LINK,
    POWER,
    POWER_BEFORE,
    REGIONAL,
    UNKNOWN,
    add_outside,
)
from netcontrol.regional_outage import WINDOW, isp_name
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.outage_sources")

SETTING = "outage_sources"
CLOUDFLARE_RADAR = "cloudflare_radar"
THOUSANDEYES = "thousandeyes"
POWEROUTAGE_US = "poweroutage_us"
DOWNDETECTOR = "downdetector"
# Also marks a stored ISP link cause as one that only an outside report explains.
_ISP_THOUGHT = "With that report, the ISP link is now thought to be the cause."


@dataclass(frozen=True)
class Source:
    """One outside source, as an administrator is told about it. ``sends`` is
    everything a request to it holds: keep it true to ``ask``."""

    name: str
    covers: str
    paid: bool
    cost: str
    sends: tuple[str, ...]
    token_help: str
    # ``ask(token, asn=..., country=..., transport=...)`` as
    # :func:`cloudflare_radar.known_outages`; for a ``by_point`` source,
    # ``ask(token, points, transport=...)`` as :func:`poweroutage_us.outages_at`;
    # for a ``by_isp`` one, ``ask(token, isp=..., country=..., transport=...)``
    # as :func:`downdetector.reported_spike`.
    ask: Callable[..., Awaitable[Any]]
    # Its only question is for the list of all network outages: no network
    # number or country is sent, and it reports nothing about a country.
    one_list: bool = False
    # Its report about a network is matched by network number alone, with no
    # place, and the alert's line says so.
    no_place: bool = False
    # It is asked whether there is a power outage at sites' coordinates.
    by_point: bool = False
    # It is asked whether users report trouble with an ISP, by name and country.
    by_isp: bool = False
    # What a test sends, when the source is asked nothing about a country.
    test_sends: str = "A test sends the same request."
    # What to check besides the key when it is refused.
    refused_help: str = "Check the key and its permissions."


SOURCES = {
    CLOUDFLARE_RADAR: Source(
        name="Cloudflare Radar",
        covers=(
            "Known internet outages and verified traffic anomalies of an ISP's network or a whole country "
            "over the last 7 days. It does not see a single site or circuit."
        ),
        paid=False,
        cost="It needs a Cloudflare account.",
        sends=(
            "The network number (ASN) of the ISP of a link with an open outage.",
            "A two-letter country code: the one Cato gives for the site, or else the one saved here.",
            "Your API key, to sign the request.",
        ),
        token_help="Create a Cloudflare API token with the Radar Read permission.",
        ask=cloudflare_radar.known_outages,
    ),
    THOUSANDEYES: Source(
        name="ThousandEyes",
        covers=(
            "Network outages that ThousandEyes Internet Insights detected on an ISP's network over the last "
            "7 days. It does not see a single site or circuit, and says nothing about a whole country."
        ),
        paid=True,
        cost="It needs your own ThousandEyes subscription with an Internet Insights license.",
        sends=(
            "A request for the network outages of the last 7 days. It names no ISP, country or site.",
            "Your API key, to sign the request.",
        ),
        token_help="Use the OAuth bearer token of a ThousandEyes user.",
        ask=thousandeyes.known_outages,
        one_list=True,
        no_place=True,
        refused_help="Check the key, its permissions and that the account has an Internet Insights license.",
    ),
    POWEROUTAGE_US: Source(
        name="PowerOutage.us",
        covers=(
            "Power outages that utilities in the US, Canada and the UK report around a site's coordinates, "
            "for a link or site that went down in the last 2 hours. Powered by PowerOutage.us."
        ),
        paid=True,
        cost=(
            "It needs your own PowerOutage.us API subscription with the Standard + Locations package. Check that your "
            "plan and its terms allow this use of the data."
        ),
        sends=(
            "The coordinates (to about 100 metres) of sites with an open outage, several sites in one request.",
            "Your API key, to sign the request.",
        ),
        token_help="Use the API key of your PowerOutage.us account.",
        ask=poweroutage_us.outages_at,
        by_point=True,
        test_sends="A test sends the key and one fixed point in the middle of the US, not a site's.",
        refused_help="Check the key and that your plan includes the Standard + Locations package.",
    ),
    DOWNDETECTOR: Source(
        name="Downdetector",
        covers=(
            "A spike in user reports about an ISP, for a link or site that went down in the last 2 hours. Reports "
            "cover a whole country, so they are weak evidence for one site."
        ),
        paid=True,
        cost=(
            "It needs your own Downdetector Enterprise API plan. Check that your plan and its terms allow this use "
            "of the data."
        ),
        sends=(
            "The name of the ISP of a link with an open outage, as the vendor, your circuit record or the ASN "
            "database gives it.",
            "A two-letter country code: the one Cato gives for the site, or else the one saved here.",
            "Your API key, to sign the request.",
        ),
        token_help="Use the ready bearer token from your Downdetector API dashboard, not a client ID and secret.",
        ask=downdetector.reported_spike,
        by_isp=True,
        refused_help="Check the key and that you have an Enterprise API plan.",
    ),
}
# A key is tried on this country when none is saved or entered.
CHECK_COUNTRY = "US"
CHECK_POINT = (39.828, -98.58)
# A source that only says how things are now (by point or by ISP) says nothing
# about a drop longer ago than this.
CURRENT_MAX_AGE = POWER_BEFORE
# Saving rewrites every source's settings at once.
_SAVE_LOCK = asyncio.Lock()
CACHE_SECONDS = 15 * 60
REFUSED_SECONDS = 60 * 60
# The longest a source's own "retry after" is followed.
MAX_WAIT_SECONDS = 60 * 60
# A link down for longer than a source is asked about is not asked about.
MAX_AGE = timedelta(days=7)

# Replaces the network in tests.
_TRANSPORT: httpx.AsyncBaseTransport | None = None
# (source, key fingerprint, "asn", "country", "point" or "isp", value) ->
# (until, answer); ``None`` for a question that got no answer. A point's answer
# is whether there is an outage there, an ISP's the company whose reports are
# spiking or "".
_CACHE: dict[tuple[str, str, str, str], tuple[float, Any]] = {}
# (source, key fingerprint) -> not asked before this.
_PAUSED: dict[tuple[str, str], float] = {}
_RUNNING: set[asyncio.Future[Any]] = set()


def clear_cache() -> None:
    _CACHE.clear()
    _PAUSED.clear()


async def load_settings() -> dict[str, dict]:
    """``{source: {"enabled", "api_token", "country"}}``, every source. The
    token is in plain text: never return or log it."""
    stored = await db.get_auth_setting(SETTING) or {}
    out = {}
    for source in SOURCES:
        own = stored.get(source) or {}
        token = own.get("api_token")
        token = token if isinstance(token, str) else ""
        out[source] = {
            "enabled": bool(own.get("enabled")) and bool(token),
            "api_token": token,
            "country": str(own.get("country") or ""),
        }
    return out


def public_settings(settings: dict[str, dict]) -> list[dict]:
    return [
        {
            "source": source,
            "name": info.name,
            "covers": info.covers,
            "paid": info.paid,
            "cost": info.cost,
            "sends": list(info.sends),
            "token_help": info.token_help,
            "check_country": CHECK_COUNTRY,
            "asks_country": not (info.one_list or info.by_point),
            "test_sends": info.test_sends,
            "enabled": settings[source]["enabled"],
            "has_api_token": bool(settings[source]["api_token"]),
            "country": settings[source]["country"],
        }
        for source, info in SOURCES.items()
    ]


def _clean_token(value: str) -> str:
    token = value.strip()
    if token and (len(token) > 500 or not token.isascii() or not token.isprintable() or " " in token):
        raise ValueError("The API key holds characters a key cannot have")
    return token


def _clean_country(value: str) -> str:
    code = value.strip().upper()
    if code and not (len(code) == 2 and code.isascii() and code.isalpha()):
        raise ValueError("The country is a two-letter code such as US or DE")
    return code


async def save_source(source: str, *, enabled: bool | None, api_token: str | None, country: str | None) -> dict:
    """Change one source (``None`` keeps a value, an empty token removes it
    and turns the source off). Raises ``ValueError`` with the reason, which
    never holds the token."""
    async with _SAVE_LOCK:
        settings = await load_settings()
        own = settings[source]
        if api_token is not None:
            own["api_token"] = _clean_token(api_token)
            if not own["api_token"]:
                own["enabled"] = False
        if country is not None:
            own["country"] = _clean_country(country)
        if enabled is not None:
            if enabled and not own["api_token"]:
                raise ValueError(f"{SOURCES[source].name} needs an API key before it can be turned on")
            own["enabled"] = enabled
        await db.set_auth_setting(SETTING, settings)
    clear_cache()
    return own


async def check_source(source: str, *, api_token: str | None, country: str | None) -> tuple[bool, str]:
    """Ask ``source`` about one country (or for its one list, or about one
    fixed point), with
    the entered token or else the stored one, and say whether it answered. Saves nothing. Raises
    ``ValueError`` when there is nothing to ask with; neither that nor the
    message holds the token."""
    info = SOURCES[source]
    own = (await load_settings())[source]
    token = _clean_token(api_token or "") or own["api_token"]
    if not token:
        raise ValueError(f"{info.name} needs an API key to be tested")
    code = own["country"] if country is None else _clean_country(country)
    try:
        if info.by_point:
            await info.ask(token, [CHECK_POINT], transport=_TRANSPORT)
        else:
            await info.ask(token, country=code or CHECK_COUNTRY, transport=_TRANSPORT)
    except SourceError as exc:
        LOGGER.warning("outage source %s: test got no answer (%s)", source, exc.reason)
        if exc.reason == "refused":
            return False, f"{info.name} refused the API key. {info.refused_help}"
        if exc.reason == "rate_limited":
            return False, f"{info.name} is limiting requests. Try again later."
        return False, f"{info.name} gave no usable answer. Check that Plexus can reach it, then try again."
    # A token that works again is not left alone for an earlier refusal.
    who = (source, fingerprint(token))
    _PAUSED.pop(who, None)
    for key in [k for k, (_, answer) in _CACHE.items() if k[:2] == who and answer is None]:
        del _CACHE[key]
    return True, f"{info.name} accepted the API key and answered."


async def _ask(source: str, token: str, kind: str, value: str) -> list[Reported] | None:
    """The source's answer about one network or country, from the cache when
    it has one; ``None`` when there is none to be had. A source with one list
    is asked for it once, and a network's outages are picked out of it."""
    info = SOURCES[source]
    who = (source, fingerprint(token))
    key = (*who, "list", "") if info.one_list else (*who, kind, value)

    def about(answer: list[Reported] | None) -> list[Reported] | None:
        if answer is None or not info.one_list:
            return answer
        return [r for r in answer if int(value) in r.asns]

    question = partial(
        info.ask,
        token,
        asn=int(value) if kind == "asn" and not info.one_list else None,
        country=value if kind == "country" else None,
        transport=_TRANSPORT,
    )
    return about(await _cached(who, key, question))


async def _cached(who: tuple[str, str], key: tuple[str, str, str, str], question: Callable[[], Awaitable[Any]]) -> Any:
    """The kept answer to ``key``, or else what ``question`` gets; ``None``
    when there is none to be had."""
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached and cached[0] > now:
        return cached[1]
    if _PAUSED.get(who, 0) > now:
        return None
    answer = None
    try:
        answer = await question()
    except SourceError as exc:
        _failed(who, exc, now)
    _keep(key, answer, now)
    return answer


async def _ask_isp(source: str, token: str, isp: str, country: str) -> str | None:
    """The company of ``country`` going by ``isp`` whose user reports are
    spiking, "" for none, ``None`` without an answer."""
    who = (source, fingerprint(token))
    question = partial(SOURCES[source].ask, token, isp=isp, country=country, transport=_TRANSPORT)
    return await _cached(who, (*who, "isp", f"{country}:{isp_name(isp)}"), question)


def _failed(who: tuple[str, str], exc: SourceError, now: float) -> None:
    if exc.reason == "refused":
        _PAUSED[who] = now + REFUSED_SECONDS
    elif exc.reason == "rate_limited":
        _PAUSED[who] = now + min(max(exc.retry_after or 0, CACHE_SECONDS), MAX_WAIT_SECONDS)
    LOGGER.warning("outage source %s: no answer (%s)", who[0], exc.reason)


def _keep(key: tuple[str, str, str, str], answer: Any, now: float) -> None:
    for old in [k for k, (until, _) in _CACHE.items() if until <= now]:
        del _CACHE[old]
    _CACHE[key] = (now + CACHE_SECONDS, answer)


async def _ask_points(source: str, token: str, points: set[tuple[float, float]]) -> set[tuple[float, float]]:
    """Which of ``points`` have an outage now, from the cache or else asked
    together, as many in a request as the source takes."""
    who = (source, fingerprint(token))
    now = time.monotonic()
    out: set[tuple[float, float]] = set()
    unknown = []
    for point in sorted(points):
        cached = _CACHE.get((*who, "point", f"{point[0]},{point[1]}"))
        if cached and cached[0] > now:
            if cached[1]:
                out.add(point)
        else:
            unknown.append(point)
    size = poweroutage_us.MAX_POINTS
    for start_at in range(0, min(len(unknown), size * poweroutage_us.MAX_REQUESTS), size):
        if _PAUSED.get(who, 0) > now:
            break
        batch = unknown[start_at : start_at + size]
        answers: list[bool | None] = [None] * len(batch)
        try:
            answers = await SOURCES[source].ask(token, batch, transport=_TRANSPORT)
        except SourceError as exc:
            _failed(who, exc, now)
        for point, answer in zip(batch, answers, strict=True):
            _keep((*who, "point", f"{point[0]},{point[1]}"), answer, now)
            if answer:
                out.add(point)
    return out


@dataclass
class _Down:
    """What a down entity's alert can be asked about."""

    since: datetime
    asn: int | None
    # "" when unknown; ``None`` when the vendor names a country that is no code.
    country: str | None
    # The site's coordinates; ``None`` without them.
    point: tuple[float, float] | None
    # The whole site is offline, not only one of its links.
    dark: bool
    # The ISP's name; "" when unknown.
    isp: str = ""


def _point(row: dict) -> tuple[float, float] | None:
    """Rounded to about 100 metres, so links of one place are one question."""
    if row.get("lat") is None or row.get("lng") is None:
        return None
    return round(float(row["lat"]), 3), round(float(row["lng"]), 3)


def _country(row: dict) -> str | None:
    if row.get("country"):
        return str(row["country"])
    named = str(row.get("place") or "").split("|")[-1].strip()
    if not named:
        return ""
    return named.upper() if len(named) == 2 and named.isalpha() else None


def _down_entities(rows: list[dict], moment: datetime) -> dict[str, _Down]:
    """By alert key: the links that are down, and the devices and the site of
    a site that is dark. A link or site is asked about by ISP only when it has
    one: a dark site with two ISPs says nothing about either."""
    found: dict[str, _Down] = {}

    def add(
        row: dict, kind: str, ident: str, since: Any, asn: int | None, *, isp: str, dark: bool = False
    ) -> None:
        at = parse_time(since)
        # A drop found after a long time without a read happened at no known time.
        if at is None or since == row.get("gap_at") or moment - at > MAX_AGE:
            return
        key = f"topo:{row['provider']}:{int(row['org_ref'])}:{kind}:{ident}"
        found[key] = _Down(at, asn, _country(row), _point(row), dark, isp)

    sites: dict[tuple, list[dict]] = defaultdict(list)
    for row in rows:
        sites[row["provider"], row["org_ref"], row["site_id"]].append(row)
    for (_, _, site_id), links in sites.items():
        live = {r["device_id"] for r in links if r["device_state"] in ("up", "degraded")}
        for row in links:
            # The same link working on the other device of a pair: the device
            # lost it, the ISP did not.
            works = any(r["name"] == row["name"] and r["device_id"] in live and r["state"] == "up" for r in links)
            if row["device_id"] in live and row["state"] == "down" and not works:
                add(row, "uplink", row["entity_id"], row["down_since"], row["asn"], isp=str(row["isp"] or ""))
        if live or any(r["device_state"] != "down" for r in links):
            continue
        asns = {r["asn"] for r in links}
        asn = asns.pop() if len(asns) == 1 else None
        names = {isp_name(r["isp"]) for r in links}
        one_isp = len(names) == 1 and len({r["asn"] for r in links if r["asn"]}) <= 1
        isp = str(links[0]["isp"] or "") if one_isp else ""
        since = max(str(r["device_down_since"] or "") for r in links)
        for row in links:
            add(row, "device", row["device_id"], since, asn, isp=isp, dark=True)
            if row["state"] == "down":
                add(row, "uplink", row["entity_id"], since, asn, isp=isp, dark=True)
        add(next((r for r in links if _point(r)), links[0]), "site", site_id, since, asn, isp=isp, dark=True)
    return found


def _overlapping(answer: list[Reported] | None, since: datetime) -> Reported | None:
    """The reported outage that was going on when the link went down."""
    matches = [r for r in answer or () if r.start <= since + WINDOW and (r.end is None or r.end >= since)]
    return min(matches, key=lambda r: (not r.power, r.kind != "outage", r.start)) if matches else None


def _said(source: str, found: Reported) -> str:
    what = "a known outage" if found.kind == "outage" else "a traffic anomaly (less traffic than usual)"
    when = f"since {found.start.astimezone(UTC):%Y-%m-%d %H:%M} UTC"
    if found.end is not None:
        when += f" until {found.end.astimezone(UTC):%Y-%m-%d %H:%M} UTC"
    return f"{SOURCES[source].name} reports {what} {when}"


def _power_cut(cause: dict, down: _Down) -> bool:
    """Make ``cause`` a power cut when a source reports a power outage around a
    site that is offline, and the cause is unknown or is the ISP link only
    because of an outside report about the ISP, so the order the sources are
    asked in does not matter. Says whether it did."""
    unexplained = cause["cause"] == UNKNOWN or (cause["cause"] == ISP_LINK and _ISP_THOUGHT in cause["evidence"])
    notes = {mark.split()[0]: note for mark, note in cause.get("outside", {}).items()}
    if not down.dark or not unexplained or not any(SOURCES[source].by_point for source in notes):
        return False
    # One level surer for each other source that names a power cut.
    backers = {
        mark.split()[0]
        for mark, note in cause["outside"].items()
        if POWER in note["backs"] and not SOURCES[mark.split()[0]].by_point
    }
    cause.update(cause=POWER, confidence=CONFIDENCES[min(len(backers), len(CONFIDENCES) - 1)])
    cause["evidence"] = [
        *(line for line in cause["evidence"] if line != _ISP_THOUGHT),
        "With the power outage reported around the site, a power cut is now thought to be the cause.",
    ]
    return True


def _added(
    stored: str | None,
    source: str,
    down: _Down,
    isp: Reported | None = None,
    area: Reported | None = None,
    spike: str = "",
) -> str | None:
    """The alert's cause with what ``source`` reports, or ``None`` to leave it.

    A report about the ISP's network backs a cause that already points at the
    ISP and explains one that was unknown, unless a power outage is reported
    around a site that is offline (:func:`_power_cut`); when it names a power cut it backs
    a power cause too. A report about the whole country is only told, as it
    does not say that this ISP or site is affected, unless it is of a power
    cut across the country: that backs a power cause. Each is added once, and
    both can be.

    For a source that gives no place, the line about the ISP's network says
    that the report may be about another area.

    A ``spike`` in user reports about the ISP (the company's name) counts as a
    report about the ISP, and says that it is weak evidence for one site."""
    try:
        cause = json.loads(stored) if stored else None
        if cause is None:
            if isp is None and not spike:
                return None
            cause = {"cause": UNKNOWN, "confidence": CONFIDENCES[0], "evidence": [], "regional": None}
        added = False
        if isp is not None or spike:
            if isp is not None:
                mark = f"{source} power" if isp.power else source
                what = ", caused by a power cut" if isp.power else ""
                line = f"{_said(source, isp)} on this ISP's network (AS{down.asn}){what}."
                if SOURCES[source].no_place:
                    line += " The report covers the ISP's whole network and may be about another area."
                backs = [ISP_LINK, REGIONAL, DEGRADATION, *([POWER] if isp.power else [])]
            else:
                mark = source
                line = (
                    f"{SOURCES[source].name} reports a spike in user reports about {spike} while this link was down. "
                    f"The reports cover the whole country ({down.country}), so this is weak evidence for this one site."
                )
                backs = [ISP_LINK, REGIONAL, DEGRADATION]
            if mark not in cause.get("outside", {}):
                add_outside(cause, mark, line, backs)
                added = True
                if cause["cause"] == UNKNOWN and not _power_cut(cause, down):
                    cause.update(cause=ISP_LINK, confidence=CONFIDENCES[0])
                    cause["evidence"].append(_ISP_THOUGHT)
        if area is not None:
            power = area.power and area.nationwide
            mark = f"{source} country power" if power else f"{source} country"
            what = ", caused by a power cut across the country" if power else ""
            where = f", for this area: {area.scope}" if area.scope else ""
            line = (
                f"{_said(source, area)} in this country ({down.country}){where}{what}; "
                "it does not say that this ISP is affected."
            )
            if mark not in cause.get("outside", {}):
                add_outside(cause, mark, line, [POWER] if power else [])
                added = True
        return json.dumps(cause) if added else None
    except AttributeError, KeyError, TypeError, ValueError:
        return None


def _powered(stored: str | None, source: str, down: _Down) -> str | None:
    """The alert's cause with a power outage ``source`` reports around the
    site, or ``None`` to leave it. It backs a power cause, and explains the
    cause of a site that is offline when that was unknown or only an outside
    report about the ISP explained it (:func:`_power_cut`); a site that still
    answers has power, so there it is only told."""
    try:
        cause = json.loads(stored) if stored else None
        if cause is None:
            if not down.dark:
                return None
            cause = {"cause": UNKNOWN, "confidence": CONFIDENCES[0], "evidence": [], "regional": None}
        added = source not in cause.get("outside", {})
        if added:
            name = SOURCES[source].name
            line = f"{name} reported a power outage around this site while it was down. Powered by {name}."
            add_outside(cause, source, line, [POWER])
        # Also after a new read of the site made the cause unknown again.
        explained = _power_cut(cause, down)
        return json.dumps(cause) if added or explained else None
    except AttributeError, KeyError, TypeError, ValueError:
        return None


async def add_to_alerts(*, now: str | None = None, settings: dict[str, dict] | None = None) -> int:
    """Ask the sources that are on about the ISPs, countries and places of the
    open outages and add what they report to those alerts. Sends no notice.
    Returns how many alerts changed. Never raises."""
    try:
        settings = settings or await load_settings()
        on = {source: own for source, own in settings.items() if own["enabled"]}
        if not on:
            return 0
        moment = parse_time(now) or datetime.now(UTC)
        down = _down_entities(await db.load_site_links(), moment)
        alerts = await db.list_open_alert_causes(down)
        if not alerts:
            return 0
        changed_ids: set[int] = set()
        for source, own in on.items():
            # By alert key, what to write on its cause.
            found: dict[str, Callable[[str | None], str | None]] = {}
            by_point = SOURCES[source].by_point
            if by_point:
                places = {}
                for alert in alerts:
                    key = str(alert["dedup_key"])
                    point = down[key].point
                    if point and moment - down[key].since <= CURRENT_MAX_AGE:
                        places[key] = point
                out = await _ask_points(source, own["api_token"], set(places.values()))
                found = {k: partial(_powered, source=source, down=down[k]) for k, p in places.items() if p in out}
            for alert in [] if by_point else alerts:
                key = str(alert["dedup_key"])
                item = down[key]
                # A copy: the country saved with one source is not another's.
                if item.country == "":
                    item = replace(item, country=own["country"])
                if SOURCES[source].by_isp:
                    current = moment - item.since <= CURRENT_MAX_AGE
                    if current and item.country and isp_name(item.isp):
                        spike = await _ask_isp(source, own["api_token"], item.isp, item.country)
                        if spike:
                            found[key] = partial(_added, source=source, down=item, spike=spike)
                    continue
                isp = area = None
                if item.asn:
                    answer = await _ask(source, own["api_token"], "asn", str(item.asn))
                    isp = _overlapping(answer, item.since)
                # A report about the ISP that names no power cut leaves a power
                # cause to be backed by one across the country.
                if (isp is None or not isp.power) and item.country and not SOURCES[source].one_list:
                    answer = await _ask(source, own["api_token"], "country", item.country)
                    if isp is not None:
                        answer = [r for r in answer or () if r.power and r.nationwide]
                    area = _overlapping(answer, item.since)
                if isp or area:
                    found[key] = partial(_added, source=source, down=item, isp=isp, area=area)
            if not found:
                continue
            # Read again: asking takes a while, and the regional update writes too.
            async with site_wan_links.REFRESH_LOCK:
                changed = {}
                for alert in await db.list_open_alert_causes(found):
                    key = str(alert["dedup_key"])
                    cause = found[key](alert.get("outage_cause"))
                    if cause is not None:
                        changed[int(alert["id"])] = cause
                await db.set_alert_causes(changed)
            changed_ids.update(changed)
        return len(changed_ids)
    except Exception as exc:  # noqa: BLE001 - the alerts stay as they are
        LOGGER.warning("outage sources: open alerts not updated: %s", type(exc).__name__)
        return 0


async def start(*, now: str | None = None) -> None:
    """Run :func:`add_to_alerts` on its own, one at a time, when a source is
    on. Returns without waiting for any source."""
    try:
        settings = await load_settings()
    except Exception as exc:  # noqa: BLE001 - tracking goes on without it
        LOGGER.warning("outage sources: settings not read: %s", type(exc).__name__)
        return
    if _RUNNING or not any(own["enabled"] for own in settings.values()):
        return
    task = asyncio.create_task(add_to_alerts(now=now, settings=settings))
    supervise_task(task, "outage sources", group=_RUNNING)
