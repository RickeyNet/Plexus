"""software_connectivity.py -- Whether the advisory feeds of the software
tracker can be reached from the Plexus server, and if not, why
(docs/software-versions.md, "Check connectivity").

``POST /api/software/sources/check`` (admin, in ``software.py``) runs
:func:`check_sources`. Every feed is checked, turned on in Settings or not:
the NVD API and the CISA KEV file (or their mirrors), the Cisco PSIRT token
endpoint and API, and the GitHub advisories API. Each goes through five
stages, and each stage reports ``ok``, ``warn``, ``fail`` or ``skipped``
with a short message, an optional detail and a hint saying what to do:

1. ``address``: the URL in use (the default or the mirror) and its host and port.
2. ``dns``: the host's A and AAAA answers on this server (the outbound
   address guard's resolver, ``net_guard._getaddrinfo``). Behind an
   environment proxy a failed lookup is a warning: the proxy resolves.
3. ``guard``: the outbound address guard (``outbound_http.guard_url``),
   with its reason and the environment variables that change it.
4. ``path``: the path trace engine of Topology Path Mode
   (``meraki_topology._path_tracer``, over the map the caller sees) traces
   TCP to the feed's addresses (at most ``MAX_TRACED_ADDRESSES``), or to the
   proxy's when one applies, from the Plexus server's address on its
   network (the software setting ``connectivity_source_address``, which the
   request may replace), as the user the network knows the server's
   traffic by when one is set (``connectivity_source_user``, a name or an
   e-mail checked by ``pathtrace.source_user``: firewall rules that name
   users or users groups are decided for it, ``Tracer.trace``
   ``source_user``).
   Without an address, or without map
   data, it is skipped or a warning, never an error.
5. ``request``: one small unauthenticated ``GET`` through
   ``outbound_http.send_request`` (guarded, pinned, honours HTTPS_PROXY):
   no credential and no API key is ever sent. Any HTTP answer means the
   network works; a failure is classified by ``unreachable_kind``.

A stage after a failed ``dns`` or ``guard`` stage is skipped. The feeds are
checked at the same time, each within ``CHECK_TIMEOUT_SECONDS``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from netcontrol.integrations.apps.advisories import API_BASE as GITHUB_API_BASE
from netcontrol.integrations.http_common import (
    UNREACHABLE_CONNECT_TIMEOUT,
    UNREACHABLE_DNS,
    UNREACHABLE_GUARD,
    UNREACHABLE_PROXY,
    UNREACHABLE_REFUSED,
    UNREACHABLE_TIMEOUT,
    UNREACHABLE_TLS,
    unreachable_kind,
)
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.integrations.pathtrace.model import (
    ALLOWED,
    BLOCKED,
    NAT,
    PARTIAL,
    UNKNOWN,
    UNREACHABLE,
)
from netcontrol.integrations.pathtrace.sweep import _deciding
from netcontrol.integrations.software.cve_enrichment import KEV_URL, NVD_API_URL
from netcontrol.integrations.software.meraki_advisories import CSAF_URL_TEMPLATE
from netcontrol.integrations.software.psirt import API_URL as PSIRT_API_URL, TOKEN_URL as PSIRT_TOKEN_URL
from netcontrol.object_scope import ObjectScope
from netcontrol.routes import meraki_topology, net_guard, software_cve, software_ghsa
from netcontrol.routes.outbound_http import (
    OutboundRequestError,
    env_proxy_for,
    guard_url,
    inspection_remedy,
    send_request,
)
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.software")

SOURCE_ADDRESS_SETTING = "connectivity_source_address"
SOURCE_USER_SETTING = "connectivity_source_user"
SETTING_DEFAULTS = {SOURCE_ADDRESS_SETTING: "", SOURCE_USER_SETTING: ""}

OK, WARN, FAIL, SKIPPED = "ok", "warn", "fail", "skipped"
_RANK = {SKIPPED: -1, OK: 0, WARN: 1, FAIL: 2}
STAGES = (
    ("address", "Address"),
    ("dns", "DNS"),
    ("guard", "Outbound address guard"),
    ("path", "Path trace"),
    ("request", "Live request"),
)
_STAGE_LABELS = dict(STAGES)

# A public CVE every NVD answers about (the request asks for one record).
PROBE_CVE = "CVE-2021-44228"
PROBE_ADVISORY = "cisco-sa-meraki-example-0001"  # a made-up ID: a 404 still proves the path
DNS_TIMEOUT_SECONDS = 5.0
REQUEST_TIMEOUT_SECONDS = 8.0
REQUEST_TOTAL_SECONDS = 12.0
# The most of an answer read: only the status matters.
PROBE_MAX_BYTES = 2048
# The whole check of one feed (the feeds run at the same time).
CHECK_TIMEOUT_SECONDS = 30.0
# Addresses of one feed traced (the first of each IP version the source has).
MAX_TRACED_ADDRESSES = 3
_MAX_MESSAGE_CHARS = 300
_USER_AGENT = "Plexus-SoftwareTracker/1.0"
_GUARD_ENV = "APP_SSRF_ALLOW and APP_SSRF_BLOCK_PRIVATE"

# Injectable for tests (httpx.MockTransport): replaces the network layer of
# the live request.
TRANSPORT: Any = None


@dataclass(frozen=True)
class FeedSource:
    key: str
    label: str
    used_by: str
    url: str
    probe_url: str
    mirror: bool
    enabled: bool
    # An endpoint that wants credentials: a 401, 403, 404 or 405 still proves
    # the network path works.
    auth_endpoint: bool = False


def _true(value: Any) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def clean_source_address(value: str) -> str:
    """``value`` as an IP address string, ``""`` to clear it. Raises
    ``ValueError`` when it is not one address."""
    text = (value or "").strip()
    if not text:
        return ""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        raise ValueError("The source address must be one IPv4 or IPv6 address") from None


def public_settings(raw: dict[str, str]) -> dict[str, Any]:
    """The connectivity check part of the admin settings view."""
    return {
        SOURCE_ADDRESS_SETTING: raw.get(SOURCE_ADDRESS_SETTING) or "",
        SOURCE_USER_SETTING: raw.get(SOURCE_USER_SETTING) or "",
    }


def feed_sources(raw: dict[str, str]) -> list[FeedSource]:
    """The feeds the tracker reads, with the address in use (a mirror set in
    Settings or the default) and whether each is turned on."""
    cve_on = bool(software_cve.public_settings(raw)["cve_enrichment_enabled"])
    psirt_on = _true(raw.get("psirt_enabled"))
    meraki_on = _true(raw.get("meraki_advisories_enabled"))
    meraki_nvd_on = meraki_on and _true(raw.get("meraki_nvd_enabled"))
    ghsa_on = bool(software_ghsa.public_settings(raw)["ghsa_enabled"])
    nvd = (raw.get("nvd_base_url") or "").strip()
    kev = (raw.get("kev_url") or "").strip()
    nvd_url = nvd or NVD_API_URL
    return [
        FeedSource(
            "nvd",
            "NVD API",
            "CVE enrichment",
            nvd_url,
            str(httpx.URL(nvd_url, params={"cveId": PROBE_CVE})),
            bool(nvd),
            cve_on or meraki_nvd_on,
        ),
        FeedSource("kev", "CISA KEV catalogue", "CVE enrichment", kev or KEV_URL, kev or KEV_URL, bool(kev), cve_on),
        FeedSource(
            "psirt_token",
            "Cisco PSIRT sign-in",
            "Cisco PSIRT sync",
            PSIRT_TOKEN_URL,
            PSIRT_TOKEN_URL,
            False,
            psirt_on or meraki_on,
            auth_endpoint=True,
        ),
        FeedSource(
            "psirt_api",
            "Cisco PSIRT API",
            "Cisco PSIRT sync",
            PSIRT_API_URL,
            PSIRT_API_URL,
            False,
            psirt_on or meraki_on,
            auth_endpoint=True,
        ),
        # Meraki advisories: the product search reuses the two Cisco hosts above;
        # the per-advisory documents come from Cisco's security centre.
        FeedSource(
            "meraki_csaf",
            "Cisco advisory documents",
            "Meraki advisories",
            CSAF_URL_TEMPLATE.split("{id}")[0],
            CSAF_URL_TEMPLATE.format(id=PROBE_ADVISORY),
            False,
            meraki_on,
            auth_endpoint=True,
        ),
        FeedSource(
            "github",
            "GitHub advisories API",
            "GitHub advisory sync",
            GITHUB_API_BASE,
            GITHUB_API_BASE + "/",
            False,
            ghsa_on,
        ),
    ]


# ── Stages ───────────────────────────────────────────────────────────────────


def _stage(key: str, status: str, message: str, *, detail: str = "", hint: str = "", **extra: Any) -> dict[str, Any]:
    return {
        "key": key,
        "label": _STAGE_LABELS[key],
        "status": status,
        "message": message[:_MAX_MESSAGE_CHARS],
        "detail": detail,
        "hint": hint,
        **extra,
    }


def _skipped(key: str, why: str) -> dict[str, Any]:
    return _stage(key, SKIPPED, f"Not run: {why}")


def _worst(statuses: list[str]) -> str:
    found = OK
    for status in statuses:
        if _RANK.get(status, -1) > _RANK[found]:
            found = status
    return found


def _proxy_shown(proxy: str) -> str:
    """``host:port`` of a proxy URL: never its user or password."""
    try:
        parts = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        port = parts.port
    except ValueError:
        return "the configured proxy"
    host = parts.hostname or "the configured proxy"
    return f"{host}:{port}" if port else host


def _proxy_target(proxy: str) -> tuple[str, int]:
    parts = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
    try:
        port = parts.port
    except ValueError:
        port = None
    return parts.hostname or "", port or (443 if parts.scheme == "https" else 80)


_DNS_REASONS = {
    socket.EAI_NONAME: "the name does not exist, or the DNS server has no answer for it",
    socket.EAI_AGAIN: "the DNS server did not answer (a temporary failure)",
}


async def resolve(host: str) -> tuple[list[str], str]:
    """``(addresses, reason)``: the A and AAAA answers for ``host`` (IPv4
    first, no repeats), or ``[]`` and why the lookup failed, in our words.
    Uses the outbound address guard's resolver, so the answer is the one the
    guard sees."""
    try:
        return [str(ipaddress.ip_address(host))], ""
    except ValueError:
        pass
    try:
        infos = await asyncio.wait_for(asyncio.to_thread(net_guard._getaddrinfo, host), DNS_TIMEOUT_SECONDS)
    except TimeoutError:
        return [], f"no DNS answer within {DNS_TIMEOUT_SECONDS:g} seconds"
    except socket.gaierror as exc:
        reason = _DNS_REASONS.get(exc.errno or 0, "the lookup failed")
        return [], reason
    except (OSError, UnicodeError) as exc:
        LOGGER.warning("connectivity check: lookup of %s failed: %s", host, type(exc).__name__)
        return [], "the lookup failed"
    found: list[str] = []
    for info in infos:
        try:
            address = str(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]))
        except ValueError, IndexError, TypeError:
            continue
        if address not in found:
            found.append(address)
    found.sort(key=lambda a: ":" in a)
    return found, "" if found else "no A or AAAA record"


async def _dns_stage(host: str, proxy: str) -> tuple[dict[str, Any], list[str]]:
    addresses, reason = await resolve(host)
    if addresses:
        v4 = [a for a in addresses if ":" not in a]
        v6 = [a for a in addresses if ":" in a]
        counts = ", ".join(text for text in (f"{len(v4)} IPv4" if v4 else "", f"{len(v6)} IPv6" if v6 else "") if text)
        return _stage("dns", OK, f"{host} resolves ({counts})", detail=", ".join(addresses)), addresses
    if proxy:
        return (
            _stage(
                "dns",
                WARN,
                f"{host} does not resolve here: {reason}",
                detail=f"Requests go through the proxy {_proxy_shown(proxy)}, which resolves the name itself.",
                hint=(
                    "The request can still work through the proxy, but the outbound address guard needs the name "
                    f"to resolve here: fix DNS on the Plexus server, or add {host} to APP_SSRF_ALLOW."
                ),
            ),
            [],
        )
    return (
        _stage(
            "dns",
            FAIL,
            f"{host} does not resolve: {reason}",
            hint=(
                "Check the DNS servers the Plexus server uses (/etc/resolv.conf, or the container's DNS settings) "
                "and that they resolve public names. If outbound traffic must go through a proxy, set HTTPS_PROXY."
            ),
        ),
        [],
    )


def _guard_hint(host: str, reason: str) -> str:
    if "does not resolve" in reason:
        return (
            f"Fix DNS on the Plexus server, or add {host} to APP_SSRF_ALLOW (a listed name is let through "
            "without a lookup; the proxy then resolves it)."
        )
    if "cloud metadata" in reason:
        return f"{host} resolves to a cloud metadata address, which is always refused. Check the name and DNS."
    if "disallowed address" in reason:
        return (
            f"{host} resolves to a private, loopback or reserved address. If that is intended (a mirror on your "
            f"network), add {host} to APP_SSRF_ALLOW, or set APP_SSRF_BLOCK_PRIVATE=false when it refuses "
            "private addresses. Otherwise check DNS on the Plexus server."
        )
    return f"See {_GUARD_ENV}."


async def _guard_stage(url: str, host: str) -> tuple[dict[str, Any], list[str]]:
    try:
        approved = [str(ip) for ip in await guard_url(url)]
    except OutboundRequestError as exc:
        reason = str(exc)
        return _stage("guard", FAIL, f"Refused: {reason}", hint=_guard_hint(host, reason)), []
    if not approved:
        return (
            _stage(
                "guard",
                WARN,
                f"Allowed by APP_SSRF_ALLOW, but {host} has no address here",
                hint="The request only works through a proxy that resolves the name (HTTPS_PROXY).",
            ),
            [],
        )
    return _stage("guard", OK, "Allowed", detail=", ".join(approved)), approved


# ── Path trace ───────────────────────────────────────────────────────────────


class _Map:
    """The path tracer shared by the feeds of one check: built once, on
    first use, and used by one trace at a time."""

    def __init__(self, scope: ObjectScope | None) -> None:
        self._scope = scope
        self._task: asyncio.Task[Tracer | None] | None = None
        self.lock = asyncio.Lock()

    async def _build(self) -> Tracer | None:
        try:
            make = await meraki_topology._path_tracer(self._scope)
            return await asyncio.to_thread(make)
        except Exception as exc:  # the map is read as Path Mode reads it; any failure is logged
            LOGGER.warning("connectivity check: the map could not be read: %s", exc, exc_info=True)
            return None

    async def tracer(self) -> Tracer | None:
        if self._task is None:
            self._task = asyncio.create_task(self._build())
        return await asyncio.shield(self._task)

    def cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()


def trace_summary(result: dict[str, Any], destination: str) -> dict[str, Any]:
    """What the check shows of one trace: the verdict, where it stops and
    what stops it, the egress to the internet and the NAT on the way, and
    the hops of the request."""
    request = result.get("request") or {}
    hops = list(request.get("hops") or [])
    stopped_at, decided_by = _deciding(result)
    internet = bool(hops) and hops[-1].get("provider") == "internet"
    egress = ""
    if internet and len(hops) > 1:
        last = hops[-2]
        egress = f"{last.get('label') or ''}" + (f" out {last['out']}" if last.get("out") else "")
    nat = [
        f"{each.get('label')}: {entry.get('where')}: {entry.get('text')}"
        for each in hops
        for entry in each.get("items") or []
        if entry.get("stage") == NAT and entry.get("status") != "info"
    ][:3]
    destination_end = result.get("destination") or {}
    return {
        "destination": destination,
        "applies": bool(result.get("applies", True)),
        "verdict": str(result.get("verdict") or UNKNOWN),
        "summary": str(result.get("summary") or ""),
        "internet": internet,
        "delivered_to": "" if internet else str(destination_end.get("label") or ""),
        "stopped_at": stopped_at,
        "decided_by": decided_by,
        "egress": egress,
        "nat": nat,
        "hops": [
            {
                "label": str(each.get("label") or ""),
                "in": str(each.get("in") or ""),
                "out": str(each.get("out") or ""),
                "status": str(each.get("status") or ""),
            }
            for each in hops
        ],
    }


def _judge_trace(summary: dict[str, Any], source: str, port: int) -> tuple[str, str, str]:
    """``(status, message, hint)`` of one traced address."""
    dest = summary["destination"]
    verdict = summary["verdict"]
    where = summary["stopped_at"]
    why = summary["decided_by"]
    if not summary["applies"] or (verdict == UNKNOWN and not summary["hops"]):
        return (
            WARN,
            f"The map has no data to trace {source} → {dest}: {summary['summary']}",
            "Add the network that holds the Plexus server to the map (a topology source, or an inventory device "
            "with its routes collected), check the source address above, then run again.",
        )
    if verdict == ALLOWED:
        if summary["internet"]:
            via = f" through {summary['egress']}" if summary["egress"] else ""
            return OK, f"{dest}: reaches the internet{via}", ""
        to = f" at {summary['delivered_to']}" if summary["delivered_to"] else ""
        return OK, f"{dest}: delivered{to}", ""
    if verdict == BLOCKED:
        return (
            FAIL,
            f"{dest}: blocked at {where}: {why}",
            f"Allow TCP/{port} from {source} to {dest} on {where} ({why.split(':', 1)[0]}).",
        )
    if verdict == UNREACHABLE:
        return (
            FAIL,
            f"{dest}: no path at {where}: {why}",
            f"Add a route to {dest} (or a default route to the internet) on {where}, or bring up the link it needs.",
        )
    if verdict == PARTIAL:
        return (
            WARN,
            f"{dest}: allowed in part at {where}: {why}",
            f"Check that the rule on {where} allows TCP/{port}.",
        )
    return (
        WARN,
        f"{dest}: could not be decided" + (f" at {where}: {why}" if where else f": {summary['summary']}"),
        "The map lacks data for this hop (rules or routes not collected). Collect it, or check the device by hand.",
    )


async def _path_stage(
    source_address: str,
    host: str,
    port: int,
    addresses: list[str],
    proxy: str,
    world: _Map,
    source_user: str = "",
) -> dict[str, Any]:
    if not source_address:
        return _stage(
            "path",
            SKIPPED,
            "Not run: no source address",
            hint="Enter the Plexus server's address on its network (as the map knows it) and run again.",
        )
    note = ""
    if proxy:
        proxy_host, port = _proxy_target(proxy)
        addresses, reason = await resolve(proxy_host) if proxy_host else ([], "no proxy host")
        note = f"Requests go through the proxy {_proxy_shown(proxy)}: traced to the proxy, not to {host}."
        if not addresses:
            return _stage(
                "path",
                WARN,
                f"The proxy's address could not be found: {reason}",
                detail=note,
                hint="Check HTTPS_PROXY and DNS on the Plexus server.",
            )
    version = ipaddress.ip_address(source_address).version
    targets = [a for a in addresses if ipaddress.ip_address(a).version == version][:MAX_TRACED_ADDRESSES]
    if not targets:
        family = f"IPv{version}"
        return _stage(
            "path",
            SKIPPED,
            f"Not run: no {family} address to trace to",
            detail=note,
            hint=f"The source address is {family}; enter the server's other address to trace this feed.",
        )
    tracer = await world.tracer()
    if tracer is None:
        return _stage(
            "path",
            WARN,
            "The map could not be read for a trace",
            detail=note,
            hint="Open Topology to check the map loads; the server log has the details.",
        )
    summaries: list[dict[str, Any]] = []
    judged: list[tuple[str, str, str]] = []
    origin = f"{source_address} as user {source_user}" if source_user else source_address
    for target in targets:
        try:
            async with world.lock:
                result = await asyncio.to_thread(
                    tracer.trace, source_address, target, protocol="tcp", port=port, source_user=source_user or None
                )
        except ValueError as exc:  # the engine's own message about the addresses
            summaries.append({"destination": target, "verdict": UNKNOWN, "summary": str(exc), "hops": []})
            judged.append((WARN, f"{target}: {exc}", "Check the source address."))
            continue
        summary = trace_summary(result, target)
        summaries.append(summary)
        judged.append(_judge_trace(summary, origin, port))
    status = _worst([j[0] for j in judged])
    first = next(j for j in judged if j[0] == status)
    message = (
        first[1] if len(judged) == 1 or status != OK else f"{len(judged)} addresses: " + "; ".join(j[1] for j in judged)
    )
    if source_user:
        message += f" (as user {source_user})"
    return _stage(
        "path",
        status,
        message,
        detail=note,
        hint=first[2],
        trace={
            "source": source_address,
            "source_user": source_user,
            "target": host if not proxy else _proxy_shown(proxy),
            "protocol": "tcp",
            "port": port,
            "via_proxy": bool(proxy),
            "results": summaries,
        },
    )


# ── Live request ─────────────────────────────────────────────────────────────


def _request_hint(kind: str, host: str, port: int, proxy: str) -> str:
    if kind == UNREACHABLE_GUARD:
        return _guard_hint(host, "")
    if kind == UNREACHABLE_PROXY:
        return (
            f"Check HTTPS_PROXY ({_proxy_shown(proxy) if proxy else 'not set'}): its address, port and credentials, "
            f"and that it allows connections to {host}:{port}."
        )
    if kind == UNREACHABLE_DNS:
        return "Check the DNS servers the Plexus server uses."
    if kind == UNREACHABLE_REFUSED:
        return (
            f"Something on the path (a firewall, or the proxy) rejects TCP/{port} to {host}. "
            "Allow outbound HTTPS from the Plexus server."
        )
    if kind == UNREACHABLE_TLS:
        return f"A firewall or proxy that inspects HTTPS may present its own certificate: {inspection_remedy(host)}."
    if kind == UNREACHABLE_CONNECT_TIMEOUT:
        return (
            f"Nothing answered the connection: a firewall probably drops outbound TCP/{port} to {host}. "
            "Allow it, or set HTTPS_PROXY if outbound traffic must go through a proxy."
        )
    if kind == UNREACHABLE_TIMEOUT:
        return "The host took the connection but did not answer in time. Try again; check the proxy or an inspecting firewall."
    return "Check DNS, the firewall and HTTPS_PROXY on the Plexus server."


def _judge_status(feed: FeedSource, response: httpx.Response) -> tuple[str, str, str]:
    """``(status, message, hint)`` of an HTTP answer: any answer proves the
    network path works; the status says whether the service is usable."""
    code = response.status_code
    if 200 <= code < 300:
        return OK, f"Answered HTTP {code}", ""
    if 300 <= code < 400:
        return OK, f"Answered HTTP {code} (a redirect, not followed): the network works", ""
    if feed.auth_endpoint and code in (400, 401, 403, 404, 405):
        return OK, f"Answered HTTP {code}, as expected without credentials: the network works", ""
    if code in (403, 429):
        detail = (response.headers.get("message") or "").strip()[:200]
        hint = "The network works. The service limits requests per address: wait and run again."
        if feed.key == "nvd":
            hint += " An NVD API key (Settings) raises the limit."
        message = f"Answered HTTP {code}: refused (rate limit or blocked)" + (f": {detail}" if detail else "")
        return WARN, message, hint
    if code >= 500:
        return WARN, f"Answered HTTP {code}: the service has a problem, the network works", "Try again later."
    hint = "Check the mirror address in Settings." if feed.mirror else "Check the address."
    return WARN, f"Answered HTTP {code}: the network works, but the address may be wrong", hint


async def _request_stage(feed: FeedSource, host: str, port: int, proxy: str) -> dict[str, Any]:
    started = time.monotonic()
    via = f" through the proxy {_proxy_shown(proxy)}" if proxy else ""
    try:
        response = await send_request(
            "GET",
            feed.probe_url,
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
            timeout_s=REQUEST_TIMEOUT_SECONDS,
            total_timeout_s=REQUEST_TOTAL_SECONDS,
            max_bytes=PROBE_MAX_BYTES,
            truncate=True,
            transport=TRANSPORT,
        )
    except (httpx.HTTPError, OutboundRequestError) as exc:
        kind, reason = unreachable_kind(exc)
        LOGGER.warning("connectivity check: %s (%s) failed: %s: %s", feed.key, host, type(exc).__name__, exc)
        return _stage(
            "request",
            FAIL,
            f"No answer{via}: {reason}",
            hint=_request_hint(kind, host, port, proxy),
            error=kind,
        )
    elapsed = round((time.monotonic() - started) * 1000)
    status, message, hint = _judge_status(feed, response)
    return _stage(
        "request",
        status,
        message + via,
        detail=f"GET {urlsplit(feed.probe_url).path or '/'} in {elapsed} ms",
        hint=hint,
        http_status=response.status_code,
    )


# ── One feed, every feed ─────────────────────────────────────────────────────


async def _run_stages(
    feed: FeedSource, source_address: str, source_user: str, world: _Map, stages: list[dict[str, Any]]
) -> None:
    parts = urlsplit(feed.url)
    host = parts.hostname or ""
    port = parts.port or 443
    proxy = env_proxy_for(feed.url)
    origin = "Mirror set in Settings" if feed.mirror else "Default address"
    stages.append(_stage("address", OK, f"{host}, TCP port {port}", detail=f"{origin}: {feed.url}"))
    dns, addresses = await _dns_stage(host, proxy)
    stages.append(dns)
    if dns["status"] == FAIL:
        stages.extend(_skipped(key, "DNS failed") for key in ("guard", "path", "request"))
        return
    guard, approved = await _guard_stage(feed.url, host)
    stages.append(guard)
    if guard["status"] == FAIL:
        stages.extend(_skipped(key, "the outbound address guard refused it") for key in ("path", "request"))
        return
    stages.append(await _path_stage(source_address, host, port, approved or addresses, proxy, world, source_user))
    stages.append(await _request_stage(feed, host, port, proxy))


def _source_report(feed: FeedSource, stages: list[dict[str, Any]]) -> dict[str, Any]:
    status = _worst([s["status"] for s in stages])
    if status == OK:
        summary = "Reachable"
        if any(s["status"] == SKIPPED for s in stages):
            summary += " (a stage was skipped)"
    else:
        first = next(s for s in stages if s["status"] == status)
        summary = f"{first['label']}: {first['message']}"
    return {
        "key": feed.key,
        "label": feed.label,
        "used_by": feed.used_by,
        "enabled": feed.enabled,
        "url": feed.url,
        "mirror": feed.mirror,
        "status": status,
        "summary": summary,
        "stages": stages,
    }


async def _check_one(feed: FeedSource, source_address: str, source_user: str, world: _Map) -> dict[str, Any]:
    stages: list[dict[str, Any]] = []
    try:
        await asyncio.wait_for(_run_stages(feed, source_address, source_user, world, stages), CHECK_TIMEOUT_SECONDS)
    except TimeoutError:
        done = {s["key"] for s in stages}
        missing = [key for key, _label in STAGES if key not in done]
        for index, key in enumerate(missing):
            if index:
                stages.append(_skipped(key, f"{_STAGE_LABELS[missing[0]]} ran out of time"))
            else:
                stages.append(
                    _stage(
                        key,
                        FAIL,
                        f"Did not finish within {CHECK_TIMEOUT_SECONDS:g} seconds",
                        hint="Something on the way did not answer in time; run the check again.",
                    )
                )
    return _source_report(feed, stages)


async def check_sources(
    raw: dict[str, str],
    source_address: str,
    *,
    source_user: str = "",
    scope: ObjectScope | None = None,
    sources: Callable[[dict[str, str]], list[FeedSource]] = feed_sources,
) -> dict[str, Any]:
    """Check every feed (see the module docstring) and return the report:
    ``checked_at``, ``source_address``, ``source_user`` (who the traces
    were from, ``""`` for none) and ``sources``, each with ``key``,
    ``label``, ``used_by``, ``enabled``, ``url``, ``mirror``, ``status``,
    ``summary`` and its ``stages``."""
    world = _Map(scope)
    feeds = sources(raw)
    try:
        checks: list[Awaitable[dict[str, Any]]] = [
            _check_one(feed, source_address, source_user, world) for feed in feeds
        ]
        reports = await asyncio.gather(*checks)
    finally:
        world.cancel()
    counts = {status: sum(1 for r in reports if r["status"] == status) for status in (OK, WARN, FAIL)}
    return {
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
        "source_address": source_address,
        "source_user": source_user,
        "counts": counts,
        "sources": list(reports),
    }
