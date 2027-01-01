"""One guarded, short-lived Catalyst SD-WAN Manager session per collection."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from email.utils import parsedate_to_datetime
from ipaddress import IPv4Address
from typing import Any
from uuid import UUID

import httpx

from netcontrol.integrations.http_common import (
    RequestPacer,
    certificate_refusal,
    clean_ca_pem,
    guard_api_host,
    retry_delay,
    validate_https_host,
)
from netcontrol.routes.outbound_http import OutboundRequestError, ResponseTooLargeError, send_request, tls_verify

MANAGER = "Cisco Catalyst SD-WAN Manager"
LOGIN = "/j_security_check"
TOKEN = "/dataservice/client/token"
LOGOUT = "/logout"
SERVER = "/dataservice/client/server"
SITES = "/dataservice/device/bfd/sites/detail"
BFD = "/dataservice/data/device/state/BFDSessions"
QUALITY = "/dataservice/statistics/approute/page"
ALARMS = "/dataservice/alarms/page"
ALARM_DETAIL = "/dataservice/alarms/uuid/"
ROUTES = "/dataservice/device/ip/routetable"
POLICY = "/dataservice/template/policy"
DATA_POLICY = f"{POLICY}/definition/data/"
POLICY_READS = {
    "central": f"{POLICY}/vsmart",
    "site": f"{POLICY}/list/site",
    "vpn": f"{POLICY}/list/vpn",
    "dataprefix": f"{POLICY}/list/dataprefix",
}
BUCKETS = ("siteup", "sitepartial", "sitedown")
READS = {
    "controllers": "/dataservice/system/device/controllers",
    "edges": "/dataservice/system/device/vedges",
    "devices": "/dataservice/device",
    **dict.fromkeys(BUCKETS, SITES),
    "transports": "/dataservice/device/tloc",
    "tunnels": BFD,
    "quality": QUALITY,
}
DATASET_SECONDS = 240
MAX_BYTES = 16 * 1024 * 1024
_LOCK_SPACE = 0x5344574E  # SDWN
_LOGOUT_SECONDS = 10


def _manager_lease(origin: str):
    import routes.database as db

    return db.SessionLock(_LOCK_SPACE, origin)


class CiscoSdwanApiError(RuntimeError):
    """Only locally authored messages; never include a response, request or cursor."""

    def __init__(self, detail: str, kind: str = "invalid", *, stop: bool = False, read: str = ""):
        super().__init__(detail)
        self.detail = detail
        self.kind = kind
        self.stop = stop
        self.read = read


def _rate_delay(attempt: int, response: httpx.Response) -> float:
    # The common helper caps Retry-After. Manager may ask for a longer pause.
    value = response.headers.get("retry-after", "").strip()
    delay = retry_delay(attempt, rate_limited=True)
    with suppress(ValueError):
        seconds = float(value)
        if math.isfinite(seconds) and seconds >= 0:
            return max(1.0, seconds)
    with suppress(TypeError, ValueError, OverflowError, OSError):
        return max(1.0, parsedate_to_datetime(value).timestamp() - time.time())
    return delay


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except (ValueError, RecursionError):
        raise CiscoSdwanApiError("Manager did not return JSON") from None


def validate_base_url(address: str) -> str:
    try:
        return str(httpx.URL(validate_https_host(address, MANAGER))).rstrip("/")
    except httpx.InvalidURL:
        raise ValueError("Invalid Manager address") from None


class CiscoSdwanClient:
    """The caller selects a dataset, never a method, URL or arbitrary query."""

    def __init__(
        self, base_url: str, username: str, password: str, *, ca_pem: str = "",
        transport: httpx.MockTransport | None = None,
    ) -> None:
        self.base_url = validate_base_url(base_url)
        if not username.strip() or not password:
            raise ValueError("Manager username and password are required")
        self._credentials = {"j_username": username, "j_password": password}
        self._verify = tls_verify(True, clean_ca_pem(ca_pem))
        self._transport = transport
        self._cookie = self._token = ""
        self._lease: Any = None
        self._normal = RequestPacer(5)
        self._bulk = RequestPacer(0.5)
        self._paused_until = 0.0
        self._used = False
        self._ready = False
        self.stats = {"requests": 0, "retries": 0, "rate_limited": 0, "logins": 0}
        self.server: dict[str, str] = {}

    @asynccontextmanager
    async def session(self) -> AsyncIterator[None]:
        if self._used:
            raise RuntimeError("Use a fresh Manager client for each collection")
        self._used = True
        try:
            await self._acquire()
            try:
                async with asyncio.timeout(DATASET_SECONDS):
                    await self._login()
            except TimeoutError:
                raise CiscoSdwanApiError("Manager sign-in timed out", "timeout", stop=True) from None
            yield
        finally:
            try:
                await self._logout()
            finally:
                self._credentials.clear()
                if self._lease is not None:
                    await self._lease.release()

    async def _acquire(self) -> None:
        await guard_api_host(self.base_url, MANAGER, lambda _: CiscoSdwanApiError("Manager address refused", "guard"))
        # Serialize the entire pass across sources and processes. Read the
        # preceding holder's cooldown only after taking the same origin lock.
        self._lease = _manager_lease(self.base_url)
        try:
            async with asyncio.timeout(DATASET_SECONDS):
                await self._lease.acquire()
                await asyncio.sleep(0.2)
                remaining = await self._lease.cooldown_remaining()
                self._paused_until = time.monotonic() + remaining
        except Exception:
            raise CiscoSdwanApiError("Manager request budget unavailable", "busy", stop=True) from None

    async def _pause(self, seconds: float) -> None:
        # Persist every 429, including sign-in, the last retry and logout.
        # A dataset deadline must not release the lease during the write.
        self._paused_until = time.monotonic() + seconds
        write = asyncio.create_task(self._lease.extend_cooldown(seconds))
        try:
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                await write
                raise
        except Exception:
            raise CiscoSdwanApiError("Could not save Manager rate limit", "busy", stop=True) from None

    async def _exchange(self, path: str, params: dict[str, str] | None = None) -> httpx.Response:
        if path not in {LOGIN, TOKEN, SERVER, LOGOUT, ROUTES, ALARMS, *READS.values(), *POLICY_READS.values()} and not any(
            path.startswith(prefix) and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", path[len(prefix):])
            for prefix in (DATA_POLICY, ALARM_DETAIL)
        ):
            raise ValueError("Unsupported Manager operation")
        method = "POST" if path in (LOGIN, LOGOUT) else "GET"
        headers = {}
        if self._cookie:
            headers["Cookie"] = f"JSESSIONID={self._cookie}"
        if self._token:
            headers["X-XSRF-TOKEN"] = self._token
        try:
            url = httpx.URL(self.base_url + path, params=params)
        except (UnicodeError, httpx.InvalidURL):
            raise CiscoSdwanApiError("Invalid Manager continuation") from None
        # httpx logs the URL at INFO and httpcore can log response cookies
        # at DEBUG. Silence only this exchange, not other tasks' HTTP logs.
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
            return await send_request(
                method, str(url), data=self._credentials if path == LOGIN else None,
                headers=headers, verify=self._verify, transport=self._transport,
                max_bytes=MAX_BYTES, timeout_s=30,
            )
        finally:
            for logger in loggers:
                logger.removeFilter(other_task)

    async def _request(self, path: str, params: dict[str, str] | None = None) -> httpx.Response:
        session_change = path in (LOGIN, LOGOUT)
        scroll = path in (QUALITY, ALARMS) and params and "scrollId" in params
        for attempt in range(1, 4):
            if (wait := self._paused_until - time.monotonic()) > 0:
                if wait >= DATASET_SECONDS:
                    raise CiscoSdwanApiError("Manager rate limit exceeds deadline", "rate_limit", stop=True)
                await asyncio.sleep(wait)
                self._paused_until = 0
            if path in (BFD, ALARMS):
                await self._bulk.wait()
            await self._normal.wait()
            if self._lease is not None and not await self._lease.held():
                raise CiscoSdwanApiError("Manager request lease lost", "busy", stop=True)
            self.stats["requests"] += 1
            try:
                response = await self._exchange(path, params)
            except OutboundRequestError:
                raise CiscoSdwanApiError("Manager address refused", "guard", stop=True) from None
            except ResponseTooLargeError:
                raise CiscoSdwanApiError("Manager response exceeded 16 MiB", "limit") from None
            except (httpx.InvalidURL, UnicodeError):
                raise CiscoSdwanApiError("Invalid Manager response") from None
            except httpx.HTTPError as exc:
                if certificate_refusal(exc):
                    raise CiscoSdwanApiError("Manager certificate verification failed", "certificate", stop=True) from None
                if scroll:
                    # A scroll can advance even if its response never arrives.
                    raise CiscoSdwanApiError("Manager scroll interrupted", "scroll") from None
                if session_change or attempt == 3 or not isinstance(exc, httpx.TransportError):
                    raise CiscoSdwanApiError("Manager request failed", "connection") from None
            else:
                status = response.status_code
                if status == 429:
                    self.stats["rate_limited"] += 1
                    await self._pause(_rate_delay(attempt, response))
                    if attempt == 3 or session_change:
                        raise CiscoSdwanApiError("Manager rate limit reached", "rate_limit", stop=True)
                    self.stats["retries"] += 1
                    continue
                if path == LOGIN and status == 401:
                    raise CiscoSdwanApiError("Manager sign-in failed", "login", stop=True)
                if status == 403:
                    raise CiscoSdwanApiError("Manager denied this read", "refused")
                if status == 401 or (path != LOGIN and status == 200 and response.content.lstrip().startswith(b"<")):
                    raise CiscoSdwanApiError("Manager session refused or expired", "expired", stop=True)
                if status == 200:
                    return response
                if scroll and status in (500, 503):
                    raise CiscoSdwanApiError("Manager scroll interrupted", "scroll")
                if status not in (500, 503) or attempt == 3 or session_change:
                    raise CiscoSdwanApiError(f"Manager returned HTTP {status}", "http")
            self.stats["retries"] += 1
            await asyncio.sleep(retry_delay(attempt) + secrets.randbelow(500) / 1000)
        raise AssertionError("unreachable")

    async def _login(self, previous: str = "") -> None:
        self.stats["logins"] += 1
        response = await self._request(LOGIN)
        cookies = [c.value for c in response.cookies.jar if c.name == "JSESSIONID" and c.value]
        if len(cookies) != 1 or not re.fullmatch(r"[\x21-\x3a\x3c-\x7e]{1,8192}", cookies[0]):
            raise CiscoSdwanApiError("Manager did not issue a session cookie", "login", stop=True)
        self._cookie = cookies[0]
        if response.content or self._cookie == previous:
            raise CiscoSdwanApiError("Manager sign-in failed", "login", stop=True)
        answer = await self._request(TOKEN)
        token = answer.content.strip()
        if "json" in answer.headers.get("content-type", "").lower() or not re.fullmatch(rb"[A-Za-z0-9._~+/=-]{1,8192}", token):
            raise CiscoSdwanApiError("Manager did not issue a text token", "login", stop=True)
        self._token = token.decode("ascii")
        try:
            body = _json(await self._request(SERVER))
        except CiscoSdwanApiError as exc:
            if exc.kind != "expired" or self.stats["logins"] != 1:
                raise
            await self._renew()
            return
        data = body.get("data") if isinstance(body, dict) and not {"error", "errors"}.intersection(body) else None
        if not isinstance(data, dict) or data.get("platformVersion") != "20.18.1":
            raise CiscoSdwanApiError("Expected Manager 20.18.1", "version", stop=True)
        if str(data.get("tenancyMode")).lower() not in ("singletenant", "single-tenant"):
            raise CiscoSdwanApiError("Expected single-tenant Manager", "tenancy", stop=True)
        tenant = data.get("tenantId", "")
        if not isinstance(tenant, str) or len(tenant) > 256:
            raise CiscoSdwanApiError("Invalid Manager tenant", "tenancy", stop=True)
        server = {"platformVersion": data["platformVersion"], "tenancyMode": data["tenancyMode"], "tenantId": tenant}
        if self.server and self.server != server:
            raise CiscoSdwanApiError("Manager identity changed during collection", "tenancy", stop=True)
        self.server = server
        self._ready = True

    async def _renew(self) -> None:
        previous = self._cookie
        await self._logout()
        try:
            await self._login(previous)
        except CiscoSdwanApiError as exc:
            exc.stop = True
            raise

    async def _logout(self) -> None:
        try:
            if self._cookie and self._paused_until - time.monotonic() < _LOGOUT_SECONDS:
                with suppress(CiscoSdwanApiError, TimeoutError):
                    async with asyncio.timeout(_LOGOUT_SECONDS):
                        await self._request(LOGOUT)
        finally:
            self._cookie = self._token = ""
            self._ready = False

    async def dataset[T](self, read: Callable[[], Awaitable[T]]) -> T:
        """One deadline, even when a fresh session needs a fresh first page."""
        try:
            async with asyncio.timeout(DATASET_SECONDS):
                try:
                    return await read()
                except CiscoSdwanApiError as exc:
                    if exc.kind == "expired" and self.stats["logins"] == 1:
                        await self._renew()
                    elif exc.kind != "scroll":
                        raise
                return await read()
        except TimeoutError:
            if self._paused_until > time.monotonic():
                raise CiscoSdwanApiError("Manager rate limit exceeds deadline", "rate_limit", stop=True) from None
            raise CiscoSdwanApiError("Manager dataset deadline reached", "timeout", stop=not self._ready) from None

    async def alarm_page(self, window: tuple[datetime, datetime], cursor: str) -> Any:
        if not self._ready:
            raise ValueError("Expected a signed-in Manager read")
        params = {"count": "1000"}
        if cursor:
            params["scrollId"] = cursor
        else:
            dates = [at.strftime("%Y-%m-%dT%H:%M:%S UTC") for at in window]
            rule = {"field": "entry_time", "type": "date", "operator": "between", "value": dates}
            params["query"] = json.dumps({"query": {"condition": "AND", "rules": [rule]}, "size": 10000})
        return _json(await self._request(ALARMS, params))

    async def alarm_detail(self, alarm_id: str) -> Any:
        if not self._ready:
            raise ValueError("Expected a signed-in Manager read")
        return _json(await self._request(ALARM_DETAIL + str(UUID(alarm_id))))

    async def path_data(self, name: str, key: str = "") -> Any:
        """Only a system IP or a canonical policy UUID can select a resource."""
        if not self._ready:
            raise ValueError("Expected a signed-in Manager read")
        if name == "routes":
            return _json(await self._request(ROUTES, {"deviceId": str(IPv4Address(key)), "address-family": "IPv4"}))
        if name == "definition":
            try:
                ident = str(UUID(key))
            except ValueError:
                raise CiscoSdwanApiError("Invalid Manager policy identifier") from None
            return _json(await self._request(DATA_POLICY + ident))
        return _json(await self._request(POLICY_READS[name]))

    async def page(self, name: str, *, count: int = 1000, cursor: str = "") -> Any:
        if name not in READS or not self._ready:
            raise ValueError("Expected a signed-in Manager read")
        params: dict[str, str] = {}
        if name in BUCKETS:
            params["state"] = name
        elif name in ("tunnels", "quality"):
            if not 1 <= count <= 10_000:
                raise ValueError("Page count must be between 1 and 10000")
            params["count"] = str(count)
            if cursor:
                params["scrollId" if name == "quality" else "startId"] = cursor
            elif name == "quality":
                rule = {"field": "entry_time", "type": "date", "operator": "last_n_hours", "value": ["1"]}
                params["query"] = json.dumps({"query": {"condition": "AND", "rules": [rule]}})
        return _json(await self._request(READS[name], params))
