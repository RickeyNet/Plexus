"""F5 BIG-IP iControl REST client - paced, read-only, token sign-in.

Design: ``docs/superpowers/specs/2026-12-31-f5-big-ip-integration-design.md``
("Sign-in with a read-only account", "Paging and rate limits"). Written from
the vendor's published pages; no BIG-IP was available, so what the design
marks ``[lab]`` is read tolerantly here and never relied on.

Sign-in
-------
``POST /mgmt/shared/authn/login`` exchanges the user name and password for a
token, sent as ``X-F5-Auth-Token`` on every later request. Basic
authentication is never used. The token is kept in memory only, never
stored or logged, reused until it nears the end of the lifetime the device
gave it, and deleted (``DELETE /mgmt/shared/authz/tokens/{token}``) when it
is replaced or the client closes. An expired token (HTTP 401) is replaced by
one new sign-in and the request is sent once more. A device keeps at most
100 tokens per user, so a client signs in at most ``MAX_SIGN_INS`` times
per ``SIGN_IN_WINDOW_SECONDS`` and then stops: a device that refuses every
token can never fill that budget.

Scope
-----
Read-only: ``GET`` under ``/mgmt/tm/`` only, besides the sign-in and the
deletion of the client's own token (``check_call``). Nothing under
``/mgmt/tm/util`` (commands) and never the user collection. Redirects are
refused and the certificate check cannot be turned off: the password and
the token only ever reach the validated host.

Paging
------
Every read sends ``$top`` and follows ``nextLink`` until none is left. Only
the path and query of ``nextLink`` are used (its host, ``localhost`` in the
vendor's samples, is dropped for the source's own address) and the path
must stay under ``/mgmt/tm/``. A collection is complete only when the items
received equal ``totalItems``; a count that changes between pages starts
the collection again once, then fails it.

Failures
--------
:class:`BigIpApiError` carries a ``kind`` (``KIND_*``), the vendor's
``message`` as ``detail`` and ``stop``: true when trying the next call
would only repeat the failure.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

import httpx

from netcontrol.integrations.http_common import (
    UNREACHABLE_GUARD,
    UNREACHABLE_TIMEOUT,
    RequestPacer,
    certificate_refusal,
    connect_failure,
    guard_api_host,
    retry_delay,
    unreachable_kind,
    validate_https_host,
)
from netcontrol.routes.outbound_http import guarded_transport, tls_verify

# Under the 60 seconds after which the device's own REST services give up.
DEFAULT_TIMEOUT_SECONDS = 55.0
# One request at a time and two a second: the management plane of a load
# balancer is never loaded by a collection.
DEFAULT_REQUESTS_PER_SECOND = 2.0
DEFAULT_MAX_TRIES = 3
DEFAULT_LOGIN_PROVIDER = "tmos"
DEFAULT_PAGE_SIZE = 200

LOGIN_PATH = "/mgmt/shared/authn/login"
TOKEN_PATH = "/mgmt/shared/authz/tokens/"
API_PREFIX = "/mgmt/tm/"
# Never read: command execution and the accounts (with their password hashes).
DENIED_PREFIXES = ("/mgmt/tm/util", "/mgmt/tm/auth/user")
TOKEN_HEADER = "X-F5-Auth-Token"
USER_AGENT = "Plexus-BigIpCollector/1.0"

# A token is treated as expired this long before the device says it is.
TOKEN_EARLY_SECONDS = 60.0
MAX_SIGN_INS = 3
SIGN_IN_WINDOW_SECONDS = 600.0

MAX_PAGES = 2_000
MAX_ITEMS = 200_000
_TRANSIENT_STATUS = frozenset({500, 502, 503})
_MAX_DETAIL_CHARS = 300
_PATH_RE = re.compile(r"^/mgmt/tm/[A-Za-z0-9_.~:%/-]+$")
_TOKEN_LIMIT_WORDS = "maximum active login tokens"

KIND_CREDENTIALS = "credentials"
KIND_TOKEN_LIMIT = "token_limit"
KIND_SIGN_IN_LIMIT = "sign_in_limit"
KIND_FORBIDDEN = "forbidden"
KIND_NOT_FOUND = "not_found"
KIND_RATE_LIMITED = "rate_limited"
KIND_BUSY = "busy"
KIND_TIMEOUT = "timeout"
KIND_CERTIFICATE = "certificate"
KIND_UNREACHABLE = "unreachable"
KIND_GUARD = "guard"
KIND_REDIRECT = "redirect"
KIND_INCOMPLETE = "incomplete"
KIND_ANSWER = "answer"
KIND_NOT_READ_ONLY = "not_read_only"
KIND_REQUEST = "request"

# How error messages name the device.
DEVICE = "the BIG-IP"
_NO_CERTIFICATE_OPTION = ""


class BigIpApiError(RuntimeError):
    """A BIG-IP API request failed.

    ``kind`` is one of the ``KIND_*`` names, ``status_code`` the HTTP status
    (``None`` when no answer came back, or for a check made by Plexus
    itself) and ``detail`` the message the device answered with. ``stop``
    says the pass must end here: the next call would fail the same way.
    """

    def __init__(
        self,
        message: str,
        *,
        kind: str,
        status_code: int | None = None,
        detail: str = "",
        stop: bool = False,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code
        self.detail = detail
        self.stop = stop


class _CountChanged(Exception):
    """The collection changed while its pages were read."""


def validate_base_url(url: str) -> str:
    """Normalise and validate the management address: ``https://host[:port]``
    and nothing else (a trailing ``/`` or ``/mgmt`` is dropped). The address
    decides where the password is sent. Raises ``ValueError`` otherwise."""
    return validate_https_host(url, "BIG-IP", ignored_paths=("/mgmt",))


def check_call(method: str, path: str) -> None:
    """Refuse every call but the ones this integration may make: a ``GET``
    under ``/mgmt/tm/`` (outside ``DENIED_PREFIXES``), the sign-in, and the
    deletion of one token. Raises :class:`BigIpApiError` otherwise; nothing
    is sent."""
    allowed = False
    if method == "GET":
        allowed = (
            bool(_PATH_RE.match(path))
            and ".." not in path.split("/")
            and not any(path == prefix or path.startswith(prefix + "/") for prefix in DENIED_PREFIXES)
        )
    elif method == "POST":
        allowed = path == LOGIN_PATH
    elif method == "DELETE":
        allowed = path.startswith(TOKEN_PATH) and "/" not in path[len(TOKEN_PATH) :] and len(path) > len(TOKEN_PATH)
    if not allowed:
        # The path of a token deletion holds the token: never name it.
        shown = "a token" if method == "DELETE" else path
        raise BigIpApiError(
            f"{method} {shown} is not a read-only BIG-IP call and is never sent", kind=KIND_NOT_READ_ONLY
        )


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def token_lifetime(token: dict[str, Any], now_epoch: float) -> float | None:
    """Seconds the token of a sign-in answer stays valid, or ``None`` when
    the answer does not say. ``timeout`` (a duration) is preferred to
    ``expirationMicros`` (a time on the device's clock, which may differ
    from ours)."""
    timeout = _number(token.get("timeout"))
    if timeout is not None and timeout > 0:
        return timeout
    micros = _number(token.get("expirationMicros"))
    if micros is not None and micros > 0:
        remaining = micros / 1_000_000 - now_epoch
        return remaining if remaining > 0 else None
    return None


def usable_seconds(lifetime: float) -> float:
    """How long a token with ``lifetime`` seconds is used before it is
    replaced: ``TOKEN_EARLY_SECONDS`` less, and never less than half, so a
    short lifetime cannot cause a sign-in per request."""
    return max(lifetime - TOKEN_EARLY_SECONDS, lifetime / 2)


class BigIpClient:
    """One read-only session on a BIG-IP, for one account.

    Construct with the *decrypted* password. The client may be kept across
    passes (one token per source); use it as an async context manager or
    call :meth:`close` when done, which deletes the token. ``ca_pem`` is a
    PEM bundle to trust instead of the system store (a private CA); there is
    no switch that turns the certificate check off.
    """

    def __init__(
        self,
        base_url: str,
        *,
        username: str,
        password: str,
        login_provider: str = DEFAULT_LOGIN_PROVIDER,
        ca_pem: str = "",
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        requests_per_second: float = DEFAULT_REQUESTS_PER_SECOND,
        max_tries: int = DEFAULT_MAX_TRIES,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = validate_base_url(base_url)
        self._username = (username or "").strip()
        self._password = password or ""
        self._login_provider = (login_provider or "").strip() or DEFAULT_LOGIN_PROVIDER
        self._ca_pem = ca_pem or ""
        self._timeout = timeout
        self._max_tries = max(1, int(max_tries))
        self._transport = transport  # injectable for tests (httpx.MockTransport)
        self._client: httpx.AsyncClient | None = None
        self._pacer = RequestPacer(requests_per_second)
        # One request in flight per device.
        self._lock = asyncio.Lock()
        self._clock = time.monotonic
        self._token = ""
        self._token_deadline: float | None = None
        self._sign_ins: list[float] = []
        # Counters surfaced in the collection report.
        self.stats = {"requests": 0, "retries": 0, "rate_limited": 0, "logins": 0, "relogins": 0}

    async def __aenter__(self) -> BigIpClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    @property
    def signed_in(self) -> bool:
        return bool(self._token)

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            await guard_api_host(
                self.base_url, "BIG-IP", lambda message: BigIpApiError(message, kind=KIND_GUARD, stop=True)
            )
            # The certificate check cannot be turned off, and redirects are
            # never followed: the credentials only reach the validated host.
            verify = tls_verify(True, self._ca_pem)
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self._timeout,
                verify=verify,
                follow_redirects=False,
                transport=self._transport or guarded_transport(self.base_url, verify),
            )
        return self._client

    # ── One exchange ───────────────────────────────────────────────────────

    def _scrub(self, text: str) -> str:
        """``text`` without the password or the token, should a device ever
        echo one in an error."""
        for secret in (self._password, self._token):
            if secret:
                text = text.replace(secret, "***")
        return text

    def _detail(self, resp: httpx.Response) -> str:
        """The ``message`` of an error answer."""
        if not resp.content:
            return ""
        try:
            body = resp.json()
        except ValueError:
            return ""
        if not isinstance(body, dict):
            return ""
        return self._scrub(str(body.get("message") or "").strip())[:_MAX_DETAIL_CHARS]

    @staticmethod
    def _no_answer(exc: BaseException, what: str) -> BigIpApiError:
        """Why a request got no HTTP answer. A refused certificate is told
        apart: it is never retried and never worked around."""
        refusal = certificate_refusal(exc)
        if refusal is not None:
            check = str(getattr(refusal, "verify_message", "") or "")
            return BigIpApiError(
                f"Plexus reached {DEVICE} but does not trust its TLS certificate"
                + (f" ({check})" if check else "")
                + ". Give this source the CA certificate that signed it, or install a certificate"
                " for this host name from a trusted CA",
                kind=KIND_CERTIFICATE,
                stop=True,
            )
        kind, _reason = unreachable_kind(exc)
        message = f"{connect_failure(exc, DEVICE, _NO_CERTIFICATE_OPTION)} ({what})"
        if kind == UNREACHABLE_TIMEOUT:
            # The device accepted the connection but this answer took too
            # long: another call may still answer.
            return BigIpApiError(message, kind=KIND_TIMEOUT)
        return BigIpApiError(message, kind=KIND_GUARD if kind == UNREACHABLE_GUARD else KIND_UNREACHABLE, stop=True)

    async def _exchange(
        self,
        method: str,
        path: str,
        *,
        what: str,
        query: list[tuple[str, str]] | None = None,
        body: dict[str, str] | None = None,
        token: str = "",
        tries: int | None = None,
        resend: bool = True,
    ) -> httpx.Response:
        """One call, answering the HTTP response of anything but a transient
        failure. 429, 500, 502, 503 and (``resend``) a request without an
        answer are tried again with a backoff, ``tries`` times in all; a
        redirect and an untrusted certificate raise at once. ``what`` names
        the call in messages (a path, never a token)."""
        check_call(method, path)
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if token:
            headers[TOKEN_HEADER] = token
        limit = self._max_tries if tries is None else max(1, tries)
        attempt = 1
        while True:
            await self._pacer.wait()
            self.stats["requests"] += 1
            rate_limited = False
            retry_after: str | None = None
            failure: BigIpApiError
            try:
                resp = await (await self._ensure_client()).request(
                    method, path, params=tuple(query) if query else None, json=body, headers=headers
                )
            except httpx.HTTPError as exc:
                failure = self._no_answer(exc, what)
                if failure.kind == KIND_CERTIFICATE or not resend:
                    raise failure from None
            else:
                status = resp.status_code
                if 300 <= status < 400:
                    raise BigIpApiError(
                        f"{DEVICE[0].upper()}{DEVICE[1:]} answered with a redirect, which is refused ({what})",
                        kind=KIND_REDIRECT,
                        status_code=status,
                        stop=True,
                    )
                rate_limited = status == 429
                if not rate_limited and status not in _TRANSIENT_STATUS:
                    return resp
                retry_after = resp.headers.get("Retry-After")
                if rate_limited:
                    self.stats["rate_limited"] += 1
                    # The device asked Plexus to slow down: the pass ends.
                    failure = BigIpApiError(
                        f"{DEVICE[0].upper()}{DEVICE[1:]} keeps limiting the request rate ({what} -> HTTP 429)",
                        kind=KIND_RATE_LIMITED,
                        status_code=status,
                        detail=self._detail(resp),
                        stop=True,
                    )
                else:
                    failure = BigIpApiError(
                        f"{DEVICE[0].upper()}{DEVICE[1:]} is busy or failed ({what} -> HTTP {status})",
                        kind=KIND_BUSY,
                        status_code=status,
                        detail=self._detail(resp),
                    )
            if attempt >= limit:
                raise failure
            self.stats["retries"] += 1
            await asyncio.sleep(retry_delay(attempt, rate_limited=rate_limited, retry_after=retry_after))
            attempt += 1

    # ── Sign-in ────────────────────────────────────────────────────────────

    async def sign_in(self) -> None:
        """Sign in when there is no usable token. Raises
        :class:`BigIpApiError` when the device refuses or cannot be reached."""
        async with self._lock:
            await self._ensure_token()

    async def _ensure_token(self) -> None:
        if self._token and self._token_deadline is not None and self._clock() >= self._token_deadline:
            # Nearly expired: give it back, so it does not count against
            # the account's token budget, and take a new one.
            await self._delete_token()
        if not self._token:
            await self._sign_in()

    async def _sign_in(self) -> None:
        if not self._username:
            raise BigIpApiError("No BIG-IP user name is set", kind=KIND_CREDENTIALS, stop=True)
        now = self._clock()
        self._sign_ins = [at for at in self._sign_ins if now - at < SIGN_IN_WINDOW_SECONDS]
        if len(self._sign_ins) >= MAX_SIGN_INS:
            raise BigIpApiError(
                f"Plexus signed in to {DEVICE} {MAX_SIGN_INS} times within "
                f"{int(SIGN_IN_WINDOW_SECONDS // 60)} minutes and its tokens kept being refused; "
                "it stops so the account's token budget is not used up",
                kind=KIND_SIGN_IN_LIMIT,
                stop=True,
            )
        self._sign_ins.append(now)
        self.stats["logins"] += 1
        # A sign-in whose answer was lost may still have made a token, so it
        # is not sent again.
        resp = await self._exchange(
            "POST",
            LOGIN_PATH,
            what="sign-in",
            body={
                "username": self._username,
                "password": self._password,
                "loginProviderName": self._login_provider,
            },
            resend=False,
        )
        status = resp.status_code
        detail = self._detail(resp)
        if status == 400 and _TOKEN_LIMIT_WORDS in detail.lower():
            raise BigIpApiError(
                f"{DEVICE[0].upper()}{DEVICE[1:]} holds the most sign-in tokens this account may have. "
                "They expire by themselves; wait, or have an administrator delete this account's tokens",
                kind=KIND_TOKEN_LIMIT,
                status_code=status,
                detail=detail,
                stop=True,
            )
        if status == 401:
            raise BigIpApiError(
                f"{DEVICE[0].upper()}{DEVICE[1:]} refused the user name or password",
                kind=KIND_CREDENTIALS,
                status_code=status,
                detail=detail,
                stop=True,
            )
        if status == 403:
            raise BigIpApiError("BIG-IP refused API access", kind=KIND_FORBIDDEN, status_code=status, stop=True)
        if status >= 400:
            raise BigIpApiError(
                f"BIG-IP sign-in -> HTTP {status}", kind=KIND_REQUEST, status_code=status, detail=detail, stop=True
            )
        answer = self._json(resp, "sign-in")
        found = answer.get("token")
        token = found if isinstance(found, dict) else {}
        value = str(token.get("token") or "")
        if not value:
            raise BigIpApiError(
                f"{DEVICE[0].upper()}{DEVICE[1:]} accepted the sign-in but returned no token",
                kind=KIND_ANSWER,
                stop=True,
            )
        self._token = value
        lifetime = token_lifetime(token, time.time())
        self._token_deadline = None if lifetime is None else self._clock() + usable_seconds(lifetime)

    async def _delete_token(self) -> None:
        """Delete the token on the device (best effort) and forget it."""
        token, self._token, self._token_deadline = self._token, "", None
        if not token or self._client is None:
            return
        try:
            await self._exchange(
                "DELETE", TOKEN_PATH + quote(token, safe=""), what="sign-out", token=token, tries=1, resend=False
            )
        except BigIpApiError:
            pass

    # ── Reads ──────────────────────────────────────────────────────────────

    @staticmethod
    def _json(resp: httpx.Response, what: str) -> dict[str, Any]:
        try:
            body = resp.json() if resp.content else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise BigIpApiError(
                f"BIG-IP {what} answered with a body that is not a JSON object",
                kind=KIND_ANSWER,
                status_code=resp.status_code,
            )
        return body

    async def _get(self, path: str, query: list[tuple[str, str]]) -> dict[str, Any]:
        """One ``GET``, answering the parsed body. A 401 takes one new token
        and sends the request once more; a second 401 means this account may
        not make this call."""
        check_call("GET", path)
        renewed = False
        while True:
            await self._ensure_token()
            resp = await self._exchange("GET", path, what=f"GET {path}", query=query, token=self._token)
            status = resp.status_code
            if status < 300:
                return self._json(resp, f"GET {path}")
            detail = self._detail(resp)
            if status == 401 and not renewed:
                # The token expired or was deleted on the device.
                renewed = True
                self.stats["relogins"] += 1
                await self._delete_token()
                continue
            if status in (401, 403):
                raise BigIpApiError(
                    f"{DEVICE[0].upper()}{DEVICE[1:]} refused GET {path} (HTTP {status}): "
                    "the account lacks the right to read it",
                    kind=KIND_FORBIDDEN,
                    status_code=status,
                    detail=detail,
                )
            if status == 404:
                raise BigIpApiError(
                    f"{DEVICE[0].upper()}{DEVICE[1:]} does not have {path} (HTTP 404)",
                    kind=KIND_NOT_FOUND,
                    status_code=status,
                    detail=detail,
                )
            raise BigIpApiError(
                f"BIG-IP GET {path} -> HTTP {status}", kind=KIND_REQUEST, status_code=status, detail=detail
            )

    @staticmethod
    def _next_page(link: Any) -> tuple[str, list[tuple[str, str]]]:
        """The path and query of a ``nextLink``. Its host is dropped: the
        request goes to the source's own address. A link that leaves
        ``/mgmt/tm/`` fails the read."""
        try:
            parts = urlsplit(str(link))
            path = parts.path
            usable = parts.scheme in ("", "https") and not parts.username and not parts.password
            check_call("GET", path)
        except ValueError, BigIpApiError:
            usable = False
            path = ""
        if not usable:
            raise BigIpApiError(
                f"{DEVICE[0].upper()}{DEVICE[1:]} named a next page outside its read-only API; the read stops",
                kind=KIND_ANSWER,
            )
        return path, parse_qsl(parts.query, keep_blank_values=True)

    async def _read_pages(self, path: str, params: dict[str, str], page_size: int, statistics: bool) -> tuple[Any, int]:
        path_now = path
        query: list[tuple[str, str]] = [*params.items(), ("$top", str(max(1, int(page_size))))]
        seen = {(path_now, tuple(query))}
        items: list[dict[str, Any]] = []
        entries: dict[str, Any] = {}
        total: int | None = None
        pages = 0
        while True:
            body = await self._get(path_now, query)
            pages += 1
            if statistics:
                found = body.get("entries")
                if isinstance(found, dict):
                    entries.update(found)
            else:
                found = body.get("items")
                page_total = _number(body.get("totalItems"))
                # An empty collection may have only kind and selfLink.
                if "items" not in body and (page_total == 0 or str(body.get("kind", "")).endswith("collection")):
                    found = []
                if not isinstance(found, list) or any(not isinstance(item, dict) for item in found):
                    raise BigIpApiError(f"BIG-IP GET {path} returned an incomplete list", kind=KIND_INCOMPLETE)
                items.extend(found)
                if page_total is not None:
                    if total is not None and int(page_total) != total:
                        raise _CountChanged
                    total = int(page_total)
            link = body.get("nextLink")
            if not link:
                break
            if pages >= MAX_PAGES or len(items) > MAX_ITEMS:
                raise BigIpApiError(f"BIG-IP GET {path} never reached its last page", kind=KIND_INCOMPLETE)
            path_now, query = self._next_page(link)
            # Some releases omit the field selection on subsequent pages.
            if "$select" in params:
                query = [(k, v) for k, v in query if k != "$select"]
                query.append(("$select", params["$select"]))
            key = (path_now, tuple(query))
            if key in seen:
                raise BigIpApiError(f"BIG-IP GET {path} named the same page twice", kind=KIND_INCOMPLETE)
            seen.add(key)
        if statistics:
            return entries, pages
        if total is not None and len(items) != total:
            raise _CountChanged
        return items, pages

    async def check_read(self, path: str, *, select: tuple[str, ...] = ()) -> None:
        """Check a permission without paging through the entire collection."""
        async with self._lock:
            query = [("$top", "1")]
            if select:
                query.append(("$select", ",".join(select)))
            await self._get(path, query)

    async def get_collection(
        self, path: str, *, params: dict[str, str] | None = None, page_size: int = DEFAULT_PAGE_SIZE
    ) -> tuple[list[dict[str, Any]], int]:
        """Every item of a collection and the number of pages read. Raises
        :class:`BigIpApiError` (``KIND_INCOMPLETE``) when the items received
        do not match ``totalItems`` on a second reading either: a partial
        list is never returned."""
        async with self._lock:
            for _reading in (1, 2):
                try:
                    return await self._read_pages(path, params or {}, page_size, False)
                except _CountChanged:
                    continue
            raise BigIpApiError(
                f"BIG-IP GET {path} kept changing while it was read; nothing of it is kept",
                kind=KIND_INCOMPLETE,
            )

    async def get_statistics(
        self, path: str, *, params: dict[str, str] | None = None, page_size: int = DEFAULT_PAGE_SIZE
    ) -> tuple[dict[str, Any], int]:
        """The ``entries`` of a statistics or status read and the number of
        pages read. ``$top`` is sent and a ``nextLink`` followed; whether a
        device pages such an answer is not documented."""
        async with self._lock:
            return await self._read_pages(path, params or {}, page_size, True)

    async def close(self) -> None:
        """Delete the token and close the connection."""
        async with self._lock:
            await self._delete_token()
            if self._client is not None:
                await self._client.aclose()
                self._client = None
