"""One guarded APIC session and origin-wide request budget per fabric scan."""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

from netcontrol.integrations.http_common import (
    MAX_RETRY_AFTER_SECONDS,
    RequestPacer,
    clean_ca_pem,
    guard_api_host,
    private_http_exchange,
    rate_delay,
    retry_delay,
    unreachable_kind,
    validate_https_host,
)
from netcontrol.routes.net_guard import IPAddress
from netcontrol.routes.outbound_http import OutboundRequestError, ResponseTooLargeError, send_request, tls_verify

from .model import NODE, PARTITIONED, POD, READ_FIELDS

MAX_SECONDS = 720
MAX_BYTES = 256 * 1024 * 1024
MAX_PAGES = 700
MAX_ROWS = 350_000
LOGIN, REFRESH, LOGOUT = "aaaLogin", "aaaRefresh", "aaaLogout"


def _origin_lease(origin: str):
    import routes.database as db

    return db.SessionLock(0x414349, origin)  # ACI


class CiscoAciApiError(RuntimeError):
    """Safe for collection diagnostics. Never include APIC text, DNs or session data."""

    def __init__(self, kind: str, *, stop: bool = False, read: str = "", page: int = 0, total: int | None = None):
        self.detail = f"APIC {read} page {page}: {kind}" if read else f"APIC: {kind}"
        super().__init__(self.detail)
        self.kind, self.stop, self.read, self.page = kind, stop, read, page
        self.total = total


def validate_base_url(address: str) -> str:
    if not address.isprintable() or any(c in address for c in "@\\?#%") or any(c.isspace() for c in address.strip()):
        raise ValueError("Invalid APIC address")
    try:
        return str(httpx.URL(validate_https_host(address, "APIC"))).rstrip("/")
    except (ValueError, httpx.InvalidURL):
        raise ValueError("Invalid APIC address") from None


def count(value: Any) -> int:
    if type(value) not in (int, str) or not re.fullmatch(r"[0-9]{1,12}", str(value)):
        raise CiscoAciApiError("schema")
    return int(value)


def _decode(response: httpx.Response) -> dict:
    """APIC also puts errors inside successful HTTP responses."""
    status = response.status_code
    if 300 <= status < 400:
        raise CiscoAciApiError("redirect", stop=True)
    body = None
    with suppress(ValueError, RecursionError):
        body = response.json()
    rows = body.get("imdata") if isinstance(body, dict) else None
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict) or "error" not in row:
                continue
            error = row["error"]
            attrs = error.get("attributes") if isinstance(error, dict) else None
            if not isinstance(attrs, dict):
                raise CiscoAciApiError("schema")
            code = str(attrs.get("code"))
            text = str(attrs.get("text", "")).lower()
            if code in ("401", "403") and any(word in text for word in (
                "token expired", "token has expired", "token timeout", "session expired",
                "session has expired", "token was invalid (old token)",
            )):
                raise CiscoAciApiError("expired")
            if code in ("401", "403") or status in (401, 403):
                raise CiscoAciApiError("restricted")
            if code == "404" or "not found" in text:
                raise CiscoAciApiError("unsupported_or_restricted")
            if code == "429" or any(word in text for word in ("too many requests", "rate limit", "throttl")):
                raise CiscoAciApiError("rate_limit")
            if any(word in text for word in (
                "too many objects", "too many results", "too many rows", "too many records",
                "too large", "result set size", "too big", "query timeout",
            )):
                raise CiscoAciApiError("too_large")
            raise CiscoAciApiError("api_error")
    if status in (401, 403):
        raise CiscoAciApiError("restricted")
    if status == 404:
        raise CiscoAciApiError("unsupported_or_restricted")
    if status == 413:
        raise CiscoAciApiError("too_large")
    if status != 200:
        raise CiscoAciApiError("http_error")
    if not isinstance(body, dict) or not isinstance(rows, list):
        raise CiscoAciApiError("schema")
    return body


class CiscoAciClient:
    def __init__(
        self, base_url: str, username: str, password: str, *, ca_pem: str = "", requests_per_minute: int = 60,
        transport: httpx.MockTransport | None = None,
    ):
        self.base_url = validate_base_url(base_url)
        if not username.strip() or not password or not 1 <= requests_per_minute <= 60:
            raise ValueError("Supply APIC credentials and a rate of 1 to 60 requests per minute")
        self._verify = tls_verify(True, clean_ca_pem(ca_pem))
        self._username, self._password = username, password
        self._transport = transport
        self._member: IPAddress | None = None
        self._interval = 60 / requests_per_minute
        self._pacer = RequestPacer(requests_per_minute / 60)
        self._lock = asyncio.Lock()
        self._cookie = ""
        self._refresh_at = self._lifetime = self._deadline = self._next = 0.0
        self._lease: Any = None
        self.stats = dict(requests=0, pages=0, rows=0, bytes=0, retries=0, rate_limited=0, logins=0, refreshes=0)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[None]:
        if self._lease is not None:
            raise RuntimeError("Use a new APIC client for each collection")
        self._lease = _origin_lease(self.base_url)
        self._deadline = time.monotonic() + MAX_SECONDS
        try:
            addresses = await guard_api_host(self.base_url, "APIC", lambda _: CiscoAciApiError("guard", stop=True))
            if not addresses:
                raise CiscoAciApiError("guard", stop=True)
            self._member = addresses[0]
            try:
                async with asyncio.timeout(30):
                    await self._lease.acquire()
                    pause = await self._lease.cooldown_remaining()
            except Exception:
                raise CiscoAciApiError("busy", stop=True) from None
            # Space the first request from the previous lease holder too.
            self._next = time.monotonic() + max(pause, self._interval)
            await self._authenticate(LOGIN)
            yield
        finally:
            try:
                if self._cookie:
                    with suppress(CiscoAciApiError, TimeoutError):
                        async with asyncio.timeout(10):
                            await self._request(LOGOUT)
            finally:
                self._cookie = self._password = self._username = ""
                await self._lease.release()

    async def _pause(self, seconds: float) -> None:
        self._next = time.monotonic() + seconds
        write = asyncio.create_task(self._lease.extend_cooldown(seconds))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            with suppress(Exception):
                await write
            raise
        except Exception:
            raise CiscoAciApiError("busy", stop=True) from None

    async def _exchange(self, name: str, page: int, size: int, root: str) -> httpx.Response:
        if self._member is None:
            raise CiscoAciApiError("guard", stop=True)
        payload = None
        params: dict[str, str | int] = {}
        if name in (LOGIN, REFRESH, LOGOUT):
            path = f"/api/{name}.json"
            if name != REFRESH:
                attrs = {"name": self._username}
                if name == LOGIN:
                    attrs["pwd"] = self._password
                payload = {"aaaUser": {"attributes": attrs}}
        elif name in READ_FIELDS:
            path = f"/api/class/{name}.json"
            params = {"order-by": f"{name}.dn|asc", "page": page, "page-size": size}
            if name == "aaaModLR":
                # The audit partition is a time window, not a subtree. Only
                # send a generated timestamp, never an APIC DN or user text.
                since = datetime.fromisoformat(root).isoformat(timespec="milliseconds")
                params["query-target-filter"] = f'ge(aaaModLR.created,"{since}")'
            elif name in PARTITIONED:
                if not (POD.fullmatch(root) or NODE.fullmatch(root)):
                    raise CiscoAciApiError("invalid_root")
                path = f"/api/mo/{quote(root, safe='/')}.json"
                params.update({"query-target": "subtree", "target-subtree-class": name})
        else:
            raise ValueError("Unknown APIC operation")
        headers = {} if name == LOGIN else {"Cookie": f"APIC-cookie={self._cookie}"}
        url = httpx.URL(self.base_url + path, params=params)
        limit = min(16 * 1024 * 1024, MAX_BYTES - self.stats["bytes"])
        if limit <= 0:
            raise CiscoAciApiError("budget", stop=True)
        if name in READ_FIELDS:
            if self.stats["pages"] >= MAX_PAGES:
                raise CiscoAciApiError("budget", stop=True)
            self.stats["pages"] += 1
        self.stats["requests"] += 1
        try:
            with private_http_exchange():
                response = await send_request(
                    "POST" if payload else "GET", str(url), json=payload, headers=headers, verify=self._verify,
                    transport=self._transport, pin_ip=self._member, max_bytes=limit,
                    timeout_s=95, connect_timeout_s=5, total_timeout_s=100,
                )
        except ResponseTooLargeError:
            self.stats["bytes"] += limit
            raise CiscoAciApiError("too_large") from None
        except OutboundRequestError:
            raise CiscoAciApiError("guard", stop=True) from None
        except httpx.TimeoutException:
            raise CiscoAciApiError("timeout") from None
        except (httpx.HTTPError, OSError) as exc:
            kind, _ = unreachable_kind(exc)
            raise CiscoAciApiError(kind, stop=kind == "tls") from None
        finally:
            # A slow guard lookup or TLS handshake must not eat into the
            # interval between actual APIC requests, even on a failed read.
            self._pacer.space_from_completion()
        self.stats["bytes"] += len(response.content)
        return response

    async def _request(self, name: str, page: int = 0, size: int = 0, root: str = "") -> tuple[dict, httpx.Response]:
        for attempt in range(1, 5):
            wait = self._next - time.monotonic()
            if wait > MAX_RETRY_AFTER_SECONDS or (wait > 0 and self._next >= self._deadline):
                raise CiscoAciApiError("rate_limit", stop=True)
            if wait > 0:
                await asyncio.sleep(wait)
            await self._pacer.wait()
            if not await self._lease.held():
                raise CiscoAciApiError("lease_lost", stop=True)
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                raise CiscoAciApiError("budget", stop=True)
            try:
                async with asyncio.timeout(remaining):
                    response = await self._exchange(name, page, size, root)
            except TimeoutError:
                raise CiscoAciApiError("budget", stop=True) from None
            except CiscoAciApiError as exc:
                if exc.kind != "timeout" or attempt == 4 or name in (LOGIN, LOGOUT):
                    raise
                kind = "timeout"
                delay = retry_delay(attempt)
            else:
                kind = "rate_limit"
                if response.status_code != 429:
                    if name == LOGOUT and response.status_code != 503:
                        return {}, response
                    try:
                        return _decode(response), response
                    except CiscoAciApiError as exc:
                        if response.status_code == 503 and exc.kind in ("http_error", "api_error"):
                            kind = "overloaded"
                        elif exc.kind != "rate_limit":
                            raise
                self.stats["rate_limited"] += 1
                delay = rate_delay(attempt, response)
            if delay > MAX_RETRY_AFTER_SECONDS:
                await self._pause(delay)
                raise CiscoAciApiError(kind, stop=True)
            await self._pause(min(MAX_RETRY_AFTER_SECONDS, delay + secrets.randbelow(500) / 1000))
            if attempt == 4 or name in (LOGIN, LOGOUT):
                raise CiscoAciApiError(kind)
            self.stats["retries"] += 1
        raise AssertionError

    async def _authenticate(self, name: str) -> None:
        self.stats["logins" if name == LOGIN else "refreshes"] += 1
        try:
            body, response = await self._request(name)
            (row,) = body["imdata"]
            (key,) = row
            if key not in (LOGIN, name):
                raise ValueError
            attrs = row[key]["attributes"]
            token = attrs["token"]
            cookies = [c for c in response.cookies.jar if c.name == "APIC-cookie" and not c.is_expired()]
            if len(cookies) != 1 or cookies[0].value != token or not re.fullmatch(r"[!-~]{1,8192}", token):
                raise ValueError
            if any(c in token for c in ';,"\\') or cookies[0].path not in ("/", "/api", "/api/"):
                raise ValueError
            lifetime = self._lifetime if name == REFRESH and "refreshTimeoutSeconds" not in attrs else count(
                attrs["refreshTimeoutSeconds"]
            )
            if lifetime <= self._interval * 2 or lifetime > 86400:
                raise ValueError
        except CiscoAciApiError as exc:
            if exc.kind == "expired" and name == REFRESH:
                raise
            raise CiscoAciApiError("login" if exc.kind == "restricted" and name == LOGIN else exc.kind, stop=True) from None
        except (KeyError, TypeError, ValueError):
            raise CiscoAciApiError("session", stop=True) from None
        self._cookie, self._lifetime = token, lifetime
        self._refresh_at = time.monotonic() + 0.8 * lifetime - min(100, lifetime / 4)

    async def page(self, name: str, page: int, size: int, root: str = "") -> dict:
        if name not in READ_FIELDS or not self._cookie:
            raise ValueError("An authenticated APIC inventory read is required")
        async with self._lock:
            try:
                if max(time.monotonic() + self._interval, self._next) >= self._refresh_at:
                    await self._authenticate(REFRESH)
                body, _ = await self._request(name, page, size, root)
            except CiscoAciApiError as exc:
                if exc.kind != "expired":
                    raise
                self._cookie = ""
                await self._authenticate(LOGIN)
                try:
                    body, _ = await self._request(name, page, size, root)
                except CiscoAciApiError as retry:
                    if retry.kind == "expired":
                        retry.stop = True
                    raise
            if not await self._lease.held():
                raise CiscoAciApiError("lease_lost", stop=True)
            self.stats["rows"] += len(body["imdata"])
            if self.stats["rows"] > MAX_ROWS:
                raise CiscoAciApiError("budget", stop=True)
            return body
