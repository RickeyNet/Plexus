"""Small helpers shared by the HTTP API clients of the integrations.

- ``validate_https_host``: the address a client sends its credentials to,
  reduced to ``https://host[:port]`` and checked (no other path, no query,
  no embedded user, never plain ``http``).
- ``RequestPacer``: spaces the requests of one client so a collection
  never loads the device or controller it reads.
- ``retry_delay``: how long to wait before retrying a failed call, with
  exponential backoff and an honoured ``Retry-After`` on HTTP 429.
- ``guard_api_host``: the outbound address guard (``net_guard``) run on
  the API host before a client opens its connection.
- ``unreachable_kind`` and ``connect_failure``: why a request got no HTTP
  answer (name, route, refused, timeout, TLS certificate), as a kind and as
  a sentence for the operator.
"""

from __future__ import annotations

import asyncio
import logging
import math
import socket
import ssl
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from netcontrol.routes.net_guard import IPAddress
from netcontrol.routes.outbound_http import GuardRefusedError, OutboundRequestError, guard_url

MAX_RETRY_AFTER_SECONDS = 60.0
MAX_BACKOFF_SECONDS = 30.0


@contextmanager
def private_http_exchange() -> Iterator[None]:
    """Keep request URLs and response cookies out of HTTP logs for this task only."""
    task = asyncio.current_task()

    def other_task(record: logging.LogRecord) -> bool:
        try:
            return asyncio.current_task() is not task
        except RuntimeError:
            return True

    loggers = [logging.getLogger(name) for name in ("httpx", "httpcore.http11", "httpcore.http2")]
    for logger in loggers:
        logger.addFilter(other_task)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(other_task)


def rate_delay(attempt: int, response: httpx.Response) -> float:
    """An uncapped Retry-After for clients that can defer an entire collection."""
    value = response.headers.get("retry-after", "").strip()
    with suppress(ValueError):
        seconds = float(value)
        if math.isfinite(seconds) and seconds >= 0:
            return max(1.0, seconds)
    with suppress(TypeError, ValueError, OverflowError, OSError):
        return max(1.0, parsedate_to_datetime(value).timestamp() - time.time())
    return retry_delay(attempt, rate_limited=True)


MAX_CA_PEM_CHARS = 65536
CA_PEM_INVALID = (
    "CA certificate: paste one or more certificates in PEM form "
    "(-----BEGIN CERTIFICATE----- ... -----END CERTIFICATE-----), and no private key"
)
_PEM_ANY_BEGIN = "-----BEGIN"
_PEM_CERT_BEGIN = "-----BEGIN CERTIFICATE-----"
_PEM_CERT_END = "-----END CERTIFICATE-----"


def _certificate_blocks(text: str) -> list[str]:
    """The certificate blocks of ``text`` in order, or none when it holds a
    PEM block of another kind (a private key) or one that never ends. One
    pass with plain searches: the text is what a person pasted, and a
    pattern that looks ahead for each block's end is slow on crafted text."""
    blocks: list[str] = []
    pos = 0
    while (start := text.find(_PEM_ANY_BEGIN, pos)) >= 0:
        if not text.startswith(_PEM_CERT_BEGIN, start):
            return []
        end = text.find(_PEM_CERT_END, start + len(_PEM_CERT_BEGIN))
        if end < 0:
            return []
        pos = end + len(_PEM_CERT_END)
        blocks.append(text[start:pos])
    return blocks


def clean_ca_pem(raw: object) -> str:
    """The CA bundle as it is stored: its certificate blocks, each on its
    own lines. Raises ``ValueError`` for text that holds anything else in
    PEM form (a private key), no certificate, or one that does not parse."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if len(text) > MAX_CA_PEM_CHARS:
        raise ValueError(CA_PEM_INVALID)
    blocks = _certificate_blocks(text)
    if not blocks:
        raise ValueError(CA_PEM_INVALID)
    bundle = "\n".join("\n".join(line.strip() for line in b.splitlines() if line.strip()) for b in blocks)
    try:
        # With ``cadata`` nothing but the bundle is loaded: it only has to parse.
        ssl.create_default_context(cadata=bundle)
    except (ssl.SSLError, ValueError):
        raise ValueError(CA_PEM_INVALID) from None
    return bundle + "\n"


def validate_https_host(url: str, label: str, *, ignored_paths: tuple[str, ...] = ()) -> str:
    """Normalise and validate the address of an API host.

    Accepts ``https://host[:port]`` (a bare host is taken as https, a
    trailing ``/`` is dropped, and so is one of ``ignored_paths``, compared
    without case) and returns just that: the URL decides where the
    credentials are sent, so no other path, no query and no embedded user is
    allowed, and ``http`` is refused. Raises ``ValueError`` with a message
    naming ``label`` otherwise.
    """
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError(f"{label} address is required")
    if "://" not in cleaned:
        cleaned = f"https://{cleaned}"
    parts = urlsplit(cleaned)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError(f"{label} address must be an https URL")
    path = parts.path.rstrip("/")
    if path.lower() in {p.lower() for p in ignored_paths}:
        path = ""
    if parts.username or parts.password or parts.query or parts.fragment or path.strip("/"):
        raise ValueError(f"{label} address must be the host only")
    try:
        port = parts.port
    except ValueError:
        raise ValueError(f"{label} address has an invalid port") from None
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    return f"https://{host}" + (f":{port}" if port else "")


async def guard_api_host(url: str, label: str, error: Callable[[str], Exception]) -> list[IPAddress]:
    """Run the outbound address guard (``net_guard``) on the API host ``url``
    before a client connects to it. Return the approved addresses for
    sessions that must select one member and keep using it.

    A refused address raises ``error(message)``: the caller passes the
    exception it raises for a device it cannot reach, so a refusal shows up
    in the collection and monitoring paths the same way, with a message that
    names the guard."""
    try:
        return await guard_url(url)
    except OutboundRequestError as exc:
        raise error(
            f"{label} address refused by the outbound address guard: {exc} "
            "(see APP_SSRF_ALLOW and APP_SSRF_BLOCK_PRIVATE)"
        ) from None


# What ``unreachable_kind`` calls each failure (the connectivity check keys
# its hints by them).
UNREACHABLE_GUARD = "guard"
UNREACHABLE_PROXY = "proxy"
UNREACHABLE_DNS = "dns"
UNREACHABLE_REFUSED = "refused"
UNREACHABLE_TLS = "tls"
UNREACHABLE_CONNECT_TIMEOUT = "connect_timeout"
UNREACHABLE_TIMEOUT = "timeout"
UNREACHABLE_CONNECT = "connect"
UNREACHABLE_OTHER = "other"


def _causes(exc: BaseException) -> list[BaseException]:
    """``exc`` and the exceptions it was raised from (httpx wraps httpcore,
    which wraps the socket or TLS error), at most a few deep."""
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in chain and len(chain) < 6:
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def certificate_refusal(exc: BaseException) -> ssl.SSLCertVerificationError | None:
    """The failed TLS certificate check behind a failed connect, if that is
    what it was."""
    return next((link for link in _causes(exc) if isinstance(link, ssl.SSLCertVerificationError)), None)


def unreachable_kind(exc: BaseException) -> tuple[str, str]:
    """``(kind, reason)`` of a request that got no HTTP answer, in our own
    words: the outbound address guard's refusal (its own text, naming the
    host and the rule), a proxy failure, a name that does not resolve, a
    refused connection, a TLS failure (an untrusted certificate first), a
    connection or answer timeout, or another connection failure. ``kind`` is
    one of the ``UNREACHABLE_*`` names."""
    if isinstance(exc, GuardRefusedError):
        return UNREACHABLE_GUARD, str(exc)
    if isinstance(exc, OutboundRequestError):
        return UNREACHABLE_GUARD, f"refused by the outbound address guard: {exc}"
    if isinstance(exc, httpx.ProxyError):
        return UNREACHABLE_PROXY, "the proxy (HTTPS_PROXY) refused or could not open the connection"
    chain = _causes(exc)
    texts = " ".join(str(link).lower() for link in chain)
    if certificate_refusal(exc) is not None or "certificate_verify_failed" in texts:
        return UNREACHABLE_TLS, "the server's TLS certificate is not trusted"
    if any(isinstance(link, ssl.SSLError) for link in chain):
        return UNREACHABLE_TLS, "the TLS handshake failed"
    if any(isinstance(link, socket.gaierror) for link in chain):
        return UNREACHABLE_DNS, "the host name does not resolve"
    if any(isinstance(link, ConnectionRefusedError) for link in chain):
        return UNREACHABLE_REFUSED, "the connection was refused"
    if isinstance(exc, httpx.ConnectTimeout):
        return UNREACHABLE_CONNECT_TIMEOUT, "no answer in time (the connection was not accepted)"
    if isinstance(exc, httpx.TimeoutException | TimeoutError):
        return UNREACHABLE_TIMEOUT, "no answer in time"
    if isinstance(exc, httpx.ConnectError | OSError):
        return UNREACHABLE_CONNECT, "could not connect (check DNS, the firewall and HTTPS_PROXY on the Plexus server)"
    return UNREACHABLE_OTHER, type(exc).__name__


def connect_failure(exc: BaseException, device: str, certificate_option: str) -> str:
    """Why a request to ``device`` ("the FMC") got no HTTP answer, as a
    sentence for the operator. A refused certificate is told apart from a
    device that cannot be reached: it names the check that failed (OpenSSL's
    fixed words, such as "self-signed certificate") and
    ``certificate_option``, the checkbox of the source that turns the check
    off."""
    kind, reason = unreachable_kind(exc)
    refusal = certificate_refusal(exc)
    if refusal is not None:
        check = str(getattr(refusal, "verify_message", "") or "")
        return (
            f"Plexus reached {device} but does not trust its TLS certificate"
            + (f" ({check})" if check else "")
            + f". If {device} uses a self-signed certificate, untick '{certificate_option}' on this source"
        )
    if kind == UNREACHABLE_CONNECT:
        reason = "could not connect (check the address, the port and the firewall between the Plexus server and it)"
    return f"Could not reach {device}: {reason}"


class RequestPacer:
    """At most ``requests_per_second`` requests, evenly spaced. Not
    reentrant-safe on its own: callers hold their own lock around a call."""

    def __init__(self, requests_per_second: float) -> None:
        rate = float(requests_per_second)
        self._min_interval = 1.0 / rate if rate > 0 else 10.0
        self._next_slot = 0.0

    async def wait(self) -> None:
        now = time.monotonic()
        start = max(now, self._next_slot)
        self._next_slot = start + self._min_interval
        if start > now:
            await asyncio.sleep(start - now)

    def space_from_completion(self) -> None:
        """Also reserve a full interval after a request with an uncertain wire start."""
        self._next_slot = time.monotonic() + self._min_interval


def retry_delay(attempt: int, *, rate_limited: bool = False, retry_after: str | None = None) -> float:
    """Seconds to wait before retry number ``attempt`` (1 for the first):
    ``2**attempt`` up to ``MAX_BACKOFF_SECONDS``; on HTTP 429 the
    ``Retry-After`` the server sent instead, between 1 second and
    ``MAX_RETRY_AFTER_SECONDS``."""
    delay = min(2.0**attempt, MAX_BACKOFF_SECONDS)
    if rate_limited:
        try:
            delay = float(retry_after) if retry_after is not None else delay
        except ValueError:
            pass
        delay = min(max(delay, 1.0), MAX_RETRY_AFTER_SECONDS)
    return delay
