"""
outbound_http.py -- The one HTTP sender for admin-configured outbound targets.

Notification webhooks, Teams cards, SIEM HTTPS sinks, event webhooks,
federation peers, secrets providers and the ChatOps adapters all send to a
URL an admin typed in. Each of them needs the same things: the SSRF
pre-check from ``net_guard``, the TLS trust choice (system CAs, a pinned PEM
bundle, or verification off), an ``httpx`` request that never follows a
redirect (a redirect would skip the SSRF check on its target), and a
connection to the address the check approved (``PinnedTransport``), so a
second DNS answer cannot send the request somewhere else. They live here
once and every sender imports them.

A client that keeps its own ``httpx.AsyncClient`` (the integration API
clients, a sync connection) gets the same check and pin on every request
from ``guarded_transport``; a caller that sends one request of its own
after ``guard_url`` pins it with ``pinned_transport``. A large file (a
vendor security feed) is streamed to disk over the same guarded, pinned
path by ``download_to_file``.

TLS contexts and connection pools are reused across requests (see
``cached_ssl_context`` and ``_POOLED_TRANSPORTS``); every request is still
checked and pinned on its own.
"""

from __future__ import annotations

import asyncio
import os
import ssl
import threading
import time
import urllib.request
import weakref
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from typing import Any
from urllib.parse import urlsplit

import httpx

from netcontrol.bounded_map import BoundedDict
from netcontrol.client_cache import ClientCache, fingerprint
from netcontrol.routes.net_guard import IPAddress, OutboundRequestError, validate_outbound_host, validate_outbound_url
from netcontrol.telemetry import redact_text

__all__ = [
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DELIVERY_ERROR_MAX_CHARS",
    "DELIVERY_RESPONSE_MAX_BYTES",
    "DownloadError",
    "ExchangeTimeoutError",
    "GuardRefusedError",
    "GuardedTransport",
    "OutboundRequestError",
    "PinnedTransport",
    "ResponseTooLargeError",
    "cached_ssl_context",
    "delivery_error_text",
    "download_to_file",
    "env_proxy_for",
    "guard_host",
    "guard_url",
    "guarded_transport",
    "inspection_remedy",
    "pinned_transport",
    "send_request",
    "tls_verify",
]


# The most decoded response body ``send_request`` reads when the caller
# names no limit of its own.
DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
# For a sender that only delivers (a notification, a log event, a webhook)
# and keeps the status and a short excerpt of the answer.
DELIVERY_RESPONSE_MAX_BYTES = 64 * 1024
# The most characters of a failed delivery such a sender keeps.
DELIVERY_ERROR_MAX_CHARS = 500
# Without a ``total_timeout_s`` the whole exchange gets this many times
# ``timeout_s``, and at least the floor.
TOTAL_TIMEOUT_FACTOR = 6
MIN_TOTAL_TIMEOUT_SECONDS = 30.0
# Asked of every target, so a small compressed answer cannot expand in
# memory before a size limit sees it.
UNCOMPRESSED = {"Accept-Encoding": "identity"}


class ResponseTooLargeError(httpx.HTTPError):
    """The target answered with more than the caller's ``max_bytes``."""


class ExchangeTimeoutError(httpx.TimeoutException, TimeoutError):
    """The whole exchange took longer than its deadline. Both an ``httpx``
    timeout, so a caller's transport-failure handling covers it, and a
    ``TimeoutError``."""


def delivery_error_text(exc: BaseException, secrets: Iterable[str] = ()) -> str:
    """What a sender keeps of a failed delivery for its status page, its
    test result and the audit trail: the exception's type and message. The
    message may quote the receiver's reply, and a receiver can echo what it
    was sent, so each of ``secrets`` (the secret values stored for the
    target) is removed by value, the rest gets the redaction of a log line
    (``telemetry.redact_text``), and the text is cut to
    ``DELIVERY_ERROR_MAX_CHARS``."""
    return redact_text(f"{type(exc).__name__}: {exc}", secrets)[:DELIVERY_ERROR_MAX_CHARS]


async def guard_url(url: str) -> list[IPAddress]:
    """SSRF pre-check. Returns the approved addresses of the URL's host;
    raises ``OutboundRequestError`` for a disallowed target.

    Runs in a thread because the check resolves the host name."""
    return await asyncio.to_thread(validate_outbound_url, url)


async def guard_host(host: str) -> list[IPAddress]:
    """``guard_url`` for a bare host name or address (an SMTP, syslog or
    directory server). Raises ``OutboundRequestError`` when it is refused."""
    return await asyncio.to_thread(validate_outbound_host, host)


def tls_verify(verify: bool = True, ca_pem: str = "") -> Any:
    """The ``verify`` value for ``httpx``: ``False`` when verification is off,
    an ``SSLContext`` trusting only ``ca_pem`` when one is given, else
    ``True`` (the system trust store). Raises ``ssl.SSLError`` for a PEM
    bundle that does not parse.

    The context for a bundle is built once and shared (``cached_ssl_context``):
    loading the bundle is the slow part of a request, and the context is
    never changed after it is built."""
    if not verify:
        return False
    if (ca_pem or "").strip():
        return cached_ssl_context(("ca_pem", fingerprint(ca_pem)), lambda: ssl.create_default_context(cadata=ca_pem))
    return True


# Built TLS contexts, keyed by everything that shapes them (the trust choice,
# a hash of the CA bundle and of any client certificate and key). A context
# is only read once built, so one serves every connection that has the same
# settings; ``_POOLABLE_CONTEXTS`` marks the ones built here.
_SSL_CONTEXTS: BoundedDict = BoundedDict(64)
_SSL_CONTEXTS_LOCK = threading.Lock()
_POOLABLE_CONTEXTS: weakref.WeakSet[ssl.SSLContext] = weakref.WeakSet()


def cached_ssl_context(key: tuple[object, ...], build: Callable[[], ssl.SSLContext]) -> ssl.SSLContext:
    """The ``SSLContext`` cached under ``key``, built by ``build`` on the
    first call. ``key`` must name every input of ``build`` that shapes the
    context, with secrets and bundles as ``client_cache.fingerprint``
    hashes. A ``build`` that raises caches nothing."""
    with _SSL_CONTEXTS_LOCK:
        ctx = _SSL_CONTEXTS.get(key)
    if ctx is not None:
        return ctx
    built = build()
    with _SSL_CONTEXTS_LOCK:
        ctx = _SSL_CONTEXTS.get(key)
        if ctx is None:  # else another thread built it first
            ctx = _SSL_CONTEXTS[key] = built
            _POOLABLE_CONTEXTS.add(ctx)
    return ctx


def _system_trust_context() -> ssl.SSLContext:
    """What ``httpx`` builds for ``verify=True`` (its CA bundle, or the one
    ``SSL_CERT_FILE`` / ``SSL_CERT_DIR`` names), built once instead of per
    request. In the container the entrypoint sets ``SSL_CERT_FILE`` when an
    administrator added CA certificates (``scripts/trusted_ca.py``)."""
    env = (os.environ.get("SSL_CERT_FILE") or "", os.environ.get("SSL_CERT_DIR") or "")
    return cached_ssl_context(("httpx-default", *env), lambda: httpx.create_ssl_context(verify=True))


# Where an administrator puts the CA certificate of a firewall or proxy that
# inspects HTTPS, next to docker-compose.yml (``scripts/trusted_ca.py`` reads
# it at every start).
TRUSTED_CA_DIR = "certs/trusted-ca/"


def inspection_remedy(host: str) -> str:
    """What an administrator does when this server refuses the certificate
    ``host`` presents because a firewall or proxy that inspects HTTPS
    re-signed it: the end of a sentence, for a warning or a hint."""
    return (
        f"exempt {host} from inspection, or put the inspecting CA's certificate in {TRUSTED_CA_DIR} and restart Plexus"
    )


# How many approved addresses of one name a request tries before giving up
# (each attempt may take the whole connect timeout).
MAX_PINNED_ADDRESSES = 3


class PinnedTransport(httpx.AsyncBaseTransport):
    """Sends each request for ``host`` to one of its approved addresses
    ``ips``: the first that accepts the connection (at most
    ``MAX_PINNED_ADDRESSES`` are tried, in order, so a name with an
    unreachable IPv6 answer still works over IPv4). Only a failed connect
    moves on to the next address; nothing was sent then.

    The request URL keeps its name for everything but the TCP connection:
    the ``Host`` header is the name, and for https the TLS server name (SNI)
    and the certificate check use the name too (httpcore's ``sni_hostname``
    extension). A request for any other host is refused: the sender never
    follows redirects, so one would only come from a bug.

    Closing this transport closes ``inner``, unless ``on_close`` is given:
    then that runs instead, once (a pooled transport that outlives the
    request is handed back, not closed)."""

    def __init__(
        self,
        host: str,
        ips: Sequence[IPAddress],
        inner: httpx.AsyncBaseTransport,
        *,
        on_close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        if not ips:
            raise ValueError("PinnedTransport needs at least one approved address")
        self._host = host.lower().rstrip(".")
        self._ips = [str(ip) for ip in ips][:MAX_PINNED_ADDRESSES]
        self._inner = inner
        self._on_close = on_close or inner.aclose
        self._closed = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host.lower().rstrip(".") != self._host:
            raise OutboundRequestError(f"request to '{request.url.host}' does not match the checked host")
        extensions = dict(request.extensions)
        if request.url.scheme == "https":
            extensions.setdefault("sni_hostname", request.url.raw_host.decode("ascii"))
        for index, ip in enumerate(self._ips):
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=ip),
                headers=request.headers,  # carries Host: <name>
                stream=request.stream,
                extensions=extensions,
            )
            try:
                return await self._inner.handle_async_request(pinned)
            except httpx.ConnectError, httpx.ConnectTimeout:
                if index == len(self._ips) - 1:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover - the loop returns or raises

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            await self._on_close()


class _SharedPool:
    """A connection pool shared by pinned requests, and how many of them use
    it now. The cache retires a pool it drops (idle, past the entry limit or
    at shutdown); a retired pool is closed when its last request ends, so
    dropping a pool never cuts off a request in flight. Leased and released
    on the event loop only."""

    def __init__(self, verify: Any) -> None:
        self.transport = httpx.AsyncHTTPTransport(verify=verify)
        self._leases = 0
        self._retired = False

    def lease(self) -> None:
        self._leases += 1

    async def release(self) -> None:
        self._leases -= 1
        if self._retired and self._leases <= 0:
            await self.transport.aclose()

    async def retire(self) -> None:
        self._retired = True
        if self._leases <= 0:
            await self.transport.aclose()


# The connection pools behind pinned requests, reused across requests. A
# pool is keyed by everything a connection in it was opened with: the event
# loop, the scheme, the host name (the TLS server name and certificate
# check), the port, the exact approved addresses and the TLS context. So a
# pooled connection only ever serves the name it was verified for, under the
# same TLS settings, and only while today's check approves exactly the
# addresses it was opened to: a different answer gets a new pool. Headers,
# credentials and cookies stay per request (a new ``AsyncClient`` each time).
_POOLED_TRANSPORTS: ClientCache[_SharedPool] = ClientCache(
    "outbound_http",
    max_entries=64,
    max_idle_s=60.0,
    close=lambda pool: pool.retire(),
)


def _pool_key(url: httpx.URL, ips: Sequence[IPAddress], verify: Any) -> tuple[object, ...] | None:
    """The ``_POOLED_TRANSPORTS`` key for a pinned request, or ``None`` when
    its TLS choice is a context this module did not build (a caller's own,
    possibly changed later): such a request gets a transport of its own."""
    if not isinstance(verify, bool) and verify not in _POOLABLE_CONTEXTS:
        return None
    return (
        asyncio.get_running_loop(),
        url.scheme,
        url.host.lower().rstrip("."),
        url.port,
        tuple(str(ip) for ip in ips[:MAX_PINNED_ADDRESSES]),
        verify,
    )


def _pinned_transport(url: str, ips: Sequence[IPAddress], verify: Any) -> PinnedTransport:
    """A ``PinnedTransport`` for ``url`` over a pooled connection pool when
    one fits (``_pool_key``), else over a new one it owns."""
    parsed = httpx.URL(url)
    key = _pool_key(parsed, ips, verify)
    if key is None:
        return PinnedTransport(parsed.host, ips, httpx.AsyncHTTPTransport(verify=verify))
    pool = _POOLED_TRANSPORTS.get(key, key, lambda: _SharedPool(verify))
    # Held until the request's client closes (``PinnedTransport.aclose``).
    pool.lease()
    return PinnedTransport(parsed.host, ips, pool.transport, on_close=pool.release)


def pinned_transport(url: str, ips: Sequence[IPAddress], verify: Any = True) -> PinnedTransport | None:
    """The ``transport`` for one request to ``url`` whose host ``guard_url``
    just approved as ``ips``: a ``PinnedTransport`` to those addresses.
    ``None`` when nothing can be pinned: the guard returned no address (an
    allow-listed name that does not resolve), or the environment names a
    proxy for ``url`` (``_env_proxy_applies``)."""
    if not ips or _env_proxy_applies(url):
        return None
    return _pinned_transport(url, ips, _system_trust_context() if verify is True else verify)


# How long a ``GuardedTransport`` reuses the guard's answer for a host. The
# connection only ever goes to an address the guard approved, so the reuse
# opens no gap between check and connect; it saves a DNS lookup per request.
GUARD_REUSE_SECONDS = 30.0


class GuardRefusedError(httpx.ConnectError, OutboundRequestError):
    """The guard refused the target of a request sent through a
    ``GuardedTransport``. Both an ``httpx`` connect error, so a client's
    handling of a host it cannot reach covers it, and an
    ``OutboundRequestError``."""


class GuardedTransport(httpx.AsyncBaseTransport):
    """The transport of a client that keeps its own ``httpx.AsyncClient``
    open across requests. Every request is checked and pinned as
    ``send_request`` does it: the guard runs on the request's host and the
    connection goes to an address it approved (``PinnedTransport``), never
    to a later DNS answer. A refused target, or a name with no address,
    raises ``GuardRefusedError`` and nothing is sent.

    The guard's answer for a host is reused for ``GUARD_REUSE_SECONDS``.
    After that the host is checked again, and the addresses in use stay
    first while the guard still approves them, so open connections are
    kept. Each scheme, host name and port has a connection pool of its
    own: a connection is only reused for the name its certificate was
    checked against. A client sends to the one host of its base URL, so
    neither map grows."""

    def __init__(self, verify: Any = True) -> None:
        self._verify = _system_trust_context() if verify is True else verify
        self._pools: dict[tuple[str, str, int | None], httpx.AsyncBaseTransport] = {}
        self._approved: dict[str, tuple[float, list[IPAddress]]] = {}

    async def _addresses(self, url: httpx.URL) -> list[IPAddress]:
        host = url.host.lower().rstrip(".")
        held = self._approved.get(host)
        now = time.monotonic()
        if held is not None and now < held[0]:
            return held[1]
        ips = await guard_url(str(url))
        if not ips:
            raise OutboundRequestError(f"host '{url.host}' does not resolve")
        if held is not None:
            ips = [ip for ip in held[1] if ip in ips] + [ip for ip in ips if ip not in held[1]]
        self._approved[host] = (now + GUARD_REUSE_SECONDS, ips)
        return ips

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            ips = await self._addresses(request.url)
        except OutboundRequestError as exc:
            raise GuardRefusedError(f"refused by the outbound address guard: {exc}", request=request) from exc
        key = (request.url.scheme, request.url.host.lower().rstrip("."), request.url.port)
        pool = self._pools.get(key)
        if pool is None:
            pool = self._pools[key] = httpx.AsyncHTTPTransport(verify=self._verify)
        return await PinnedTransport(request.url.host, ips, pool).handle_async_request(request)

    async def aclose(self) -> None:
        pools, self._pools = list(self._pools.values()), {}
        for pool in pools:
            await pool.aclose()


def guarded_transport(url: str, verify: Any = True) -> GuardedTransport | None:
    """The ``transport`` for an ``httpx.AsyncClient`` that sends to ``url``
    and stays open across requests: a ``GuardedTransport`` with the TLS
    trust ``verify`` (the client's own ``verify`` is not used once it has a
    transport). ``None`` when the environment names a proxy for ``url``:
    ``httpx`` then sends through the proxy, which resolves and connects,
    and nothing is pinned, as in ``send_request``."""
    return None if _env_proxy_applies(url) else GuardedTransport(verify)


def env_proxy_for(url: str) -> str:
    """The proxy URL from the environment (``HTTPS_PROXY`` and the like,
    minus ``NO_PROXY``) that ``httpx`` would send ``url`` through, or ``""``.
    It may hold a user and password: never show it as it is."""
    parts = urlsplit(url)
    proxies = urllib.request.getproxies()
    proxy = str(proxies.get(parts.scheme.lower()) or proxies.get("all") or "")
    if not proxy:
        return ""
    host = (parts.hostname or "").lower()
    for entry in str(proxies.get("no") or "").split(","):
        entry = entry.strip().lower().lstrip(".")
        if entry == "*" or (entry and (host == entry or host.endswith("." + entry))):
            return ""
    return proxy


def _env_proxy_applies(url: str) -> bool:
    """Whether ``httpx`` would send ``url`` through a proxy from the
    environment (``env_proxy_for``). Such a request is not pinned: the proxy
    resolves and connects."""
    return bool(env_proxy_for(url))


async def send_request(
    method: str,
    url: str,
    *,
    content: bytes | str | None = None,
    data: dict[str, Any] | None = None,
    json: Any = None,
    headers: dict[str, str] | None = None,
    verify: Any = True,
    timeout_s: float = 10.0,
    connect_timeout_s: float | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    pin_ip: IPAddress | None = None,
    max_bytes: int | None = DEFAULT_MAX_RESPONSE_BYTES,
    total_timeout_s: float | None = None,
    truncate: bool = False,
    inspect: Callable[[httpx.Response], None] | None = None,
) -> httpx.Response:
    """Guard ``url``, then send one request to an address the guard
    approved (``PinnedTransport``); redirects are never followed.

    Raises ``OutboundRequestError`` when the target is rejected and the
    ``httpx`` error on a transport failure. The caller judges the status.
    ``data`` is a form body (``application/x-www-form-urlencoded``).
    ``transport`` replaces the network layer (tests pass an ``httpx.MockTransport``).
    With ``pin_ip``, recheck the guard but use only that session member, even
    if the answers change order. Fail closed when it disappears or a proxy
    would prevent pinning. The original hostname still governs TLS and Host.

    ``max_bytes`` bounds the decoded response body
    (``DEFAULT_MAX_RESPONSE_BYTES`` unless the caller names a limit; ``None``
    reads it whole): it is read in chunks and ``ResponseTooLargeError`` (an
    ``httpx.HTTPError``) is raised past the limit, before the rest is read.
    With ``truncate`` the body is cut at the limit instead and the response
    is returned: for a sender that judges the status and keeps an excerpt,
    where a long answer to a delivered message is not a failure.

    ``timeout_s`` is httpx's timeout per connect / read / write (override
    just the connect phase with ``connect_timeout_s``), so a target
    that sends a byte now and then never trips it; ``total_timeout_s``
    bounds the whole exchange (``ExchangeTimeoutError``). Left out, it is
    ``TOTAL_TIMEOUT_FACTOR`` times ``timeout_s`` and at least
    ``MIN_TOTAL_TIMEOUT_SECONDS``.

    ``inspect`` (with a ``max_bytes``) is called with the streamed response
    before its body is read, while its connection is open: a synthetic
    probe reads the peer certificate there
    (``extensions["network_stream"]``)."""
    deadline = (
        total_timeout_s
        if total_timeout_s is not None
        else max(MIN_TOTAL_TIMEOUT_SECONDS, timeout_s * TOTAL_TIMEOUT_FACTOR)
    )
    ips = await guard_url(url)
    if verify is True:
        # Same trust as httpx's own default, without reloading the bundle.
        verify = _system_trust_context()
    if pin_ip is not None:
        if pin_ip not in ips:
            raise OutboundRequestError("The pinned session address is no longer approved")
        if transport is not None:
            transport = PinnedTransport(httpx.URL(url).host, [pin_ip], transport)
        else:
            transport = pinned_transport(url, [pin_ip], verify)
            if transport is None:
                raise OutboundRequestError("The session requires a direct connection to the pinned address")
    elif transport is None:
        transport = pinned_transport(url, ips, verify)
    timeout = timeout_s if connect_timeout_s is None else httpx.Timeout(timeout_s, connect=connect_timeout_s)
    async with httpx.AsyncClient(
        timeout=timeout, verify=verify, follow_redirects=False, transport=transport
    ) as client:
        request_headers = httpx.Headers(headers)
        if "accept-encoding" not in request_headers:
            request_headers.update(UNCOMPRESSED)
        request = client.build_request(
            method.upper(), url, content=content, data=data, json=json, headers=request_headers
        )
        try:
            async with asyncio.timeout(deadline):
                if max_bytes is None:
                    return await client.send(request)
                return await _send_bounded(client, request, max_bytes, truncate, inspect)
        except TimeoutError as exc:
            # httpx's own timeouts are not ``TimeoutError``: this is the deadline.
            raise ExchangeTimeoutError(f"No complete answer within {deadline:g} seconds", request=request) from exc


class DownloadError(httpx.HTTPError):
    """A download answered with something other than a plain ``200`` body
    (a redirect, an error status or a compressed body)."""


# How much of a download is held in memory before it is written out.
DOWNLOAD_BUFFER_BYTES = 1024 * 1024


async def download_to_file(
    url: str,
    path: str,
    *,
    max_bytes: int,
    total_timeout_s: float,
    timeout_s: float = 30.0,
    verify: Any = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    """Guard ``url``, then stream one ``GET`` of it to the new file ``path``
    (created exclusively; it must not exist) and return the bytes written.

    The same path as ``send_request``: the outbound address guard, a
    connection to an address it approved (``PinnedTransport``), the TLS
    trust ``verify``, no redirects. At most ``DOWNLOAD_BUFFER_BYTES`` are
    held in memory; the file is written from a worker thread, so the event
    loop never waits on the disk. The body is asked for and accepted
    uncompressed only (``Accept-Encoding: identity``; a ``Content-Encoding``
    in the answer raises ``DownloadError``), so a small compressed answer
    cannot expand in memory. Past ``max_bytes`` it raises
    ``ResponseTooLargeError``; a status other than 200 raises
    ``DownloadError``; past ``total_timeout_s`` ``ExchangeTimeoutError``.
    A failed download leaves a partial file for the caller to discard."""
    ips = await guard_url(url)
    if verify is True:
        verify = _system_trust_context()
    if transport is None:
        transport = pinned_transport(url, ips, verify)
    async with httpx.AsyncClient(
        timeout=timeout_s, verify=verify, follow_redirects=False, transport=transport
    ) as client:
        request = client.build_request("GET", url, headers=UNCOMPRESSED)
        try:
            async with asyncio.timeout(total_timeout_s):
                return await _download_body(client, request, path, max_bytes)
        except TimeoutError as exc:
            raise ExchangeTimeoutError(
                f"No complete answer within {total_timeout_s:g} seconds", request=request
            ) from exc


async def _download_body(client: httpx.AsyncClient, request: httpx.Request, path: str, max_bytes: int) -> int:
    streamed = await client.send(request, stream=True)
    try:
        if streamed.status_code != 200:
            raise DownloadError(f"The answer was HTTP {streamed.status_code}, not 200")
        if streamed.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
            raise DownloadError("The answer is compressed although an uncompressed body was asked for")
        length = streamed.headers.get("content-length", "")
        if length.isdigit() and int(length) > max_bytes:
            raise ResponseTooLargeError(f"The response is larger than {max_bytes} bytes")
        stream = await asyncio.to_thread(open, path, "xb")
        try:
            written = 0
            buffer = bytearray()
            async for chunk in streamed.aiter_raw():
                written += len(chunk)
                if written > max_bytes:
                    raise ResponseTooLargeError(f"The response is larger than {max_bytes} bytes")
                buffer += chunk
                if len(buffer) >= DOWNLOAD_BUFFER_BYTES:
                    await asyncio.to_thread(stream.write, bytes(buffer))
                    buffer.clear()
            if buffer:
                await asyncio.to_thread(stream.write, bytes(buffer))
        finally:
            await asyncio.to_thread(stream.close)
        return written
    finally:
        await streamed.aclose()


async def _send_bounded(
    client: httpx.AsyncClient,
    request: httpx.Request,
    max_bytes: int,
    truncate: bool = False,
    inspect: Callable[[httpx.Response], None] | None = None,
) -> httpx.Response:
    """Send ``request`` and read at most ``max_bytes`` of decoded body: past
    it the response is refused, or cut there with ``truncate``. ``inspect``
    sees the streamed response first (``send_request``). A body compressed
    although ``UNCOMPRESSED`` was asked for is decoded here, never more than
    the limit at a time; an encoding other than gzip or deflate is refused."""
    streamed = await client.send(request, stream=True)
    try:
        if inspect is not None:
            inspect(streamed)
        # A response already read (a body given as bytes, as a mock
        # transport builds it) is decoded by httpx already.
        consumed = streamed.is_stream_consumed
        decoder = None if consumed else _bounded_decoder(streamed.headers.get("content-encoding", ""))
        body = bytearray()
        async for raw in _raw_chunks(streamed, consumed):
            data = raw
            while data:
                if decoder is None:
                    body += data
                    data = b""
                else:
                    # At most one byte past the limit per call; the rest of
                    # the input waits in ``unconsumed_tail``.
                    try:
                        body += decoder.decompress(data, max_bytes - len(body) + 1)
                    except zlib.error as exc:
                        raise httpx.DecodingError(f"The compressed answer does not decode: {exc}") from exc
                    data = decoder.unconsumed_tail
                if len(body) > max_bytes:
                    if not truncate:
                        raise ResponseTooLargeError(f"The response is larger than {max_bytes} bytes")
                    del body[max_bytes:]
                    break
            if len(body) >= max_bytes and truncate:
                break
    finally:
        await streamed.aclose()
    # The body above is already decoded: drop the headers that describe
    # the bytes on the wire so the response is not decoded a second time.
    headers = [
        (name, value)
        for name, value in streamed.headers.multi_items()
        if name.lower() not in ("content-encoding", "content-length", "transfer-encoding")
    ]
    return httpx.Response(streamed.status_code, headers=headers, content=bytes(body), request=request)


async def _raw_chunks(response: httpx.Response, consumed: bool) -> AsyncIterator[bytes]:
    if consumed:
        yield response.content
        return
    async for chunk in response.aiter_raw():
        yield chunk


def _bounded_decoder(content_encoding: str) -> Any:
    """A ``zlib`` decompressor for a gzip or deflate ``Content-Encoding``,
    ``None`` for an uncompressed body; any other encoding is refused."""
    encoding = content_encoding.strip().lower()
    if encoding in ("", "identity"):
        return None
    if encoding in ("gzip", "x-gzip", "deflate"):
        # 32 + MAX_WBITS takes a gzip or a zlib header.
        return zlib.decompressobj(32 + zlib.MAX_WBITS)
    raise httpx.DecodingError(f"The answer uses an encoding that is not read: {content_encoding}")
