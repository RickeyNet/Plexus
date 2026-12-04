"""The common part of the application checks (``netcontrol.integrations.apps``).

An application check is one synthetic probe of type ``app``
(``netcontrol.synthetic_probes.check_app``): it reads an application's own
HTTP API and answers like any other probe check (up / down, latency, a short
detail), plus what the application reports about itself (``facts``).

- ``AppContext``: one check's connection to the application: the base URL,
  the credential, the TLS verification switch, the time budget and the
  outbound path every request takes (``outbound_http.send_request``: the
  outbound address guard, the approved address pinned, no redirects, the
  body capped). ``get`` sends one GET; ``json`` parses a body defensively
  (an object or a list, else ``None``); ``text`` and ``version`` reduce an
  untrusted value to short text safe to store and show. No body, header or
  credential is ever kept.
- ``AppMonitor``: what one application module provides (key, labels,
  whether the credential is required, how it is sent, the advisory repository
  and the platforms of its components, and ``check``).
- ``AppCheck``: what ``check`` returns.
- ``component`` / ``facts``: the normalized facts every application stores
  (``app_json`` of the probe; see ``docs/app-monitoring.md``).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from netcontrol.routes import outbound_http

# The most decoded body one API answer may have (an answer past it is a
# failed read, not a truncated one: half a JSON document is not parsed).
JSON_MAX_BYTES = 256 * 1024
# A list answer (sessions) may be longer.
LIST_MAX_BYTES = 1024 * 1024
TEXT_MAX = 80
CREDENTIAL_MAX = 4096
USER_AGENT = "Plexus-Probe/1.0"
# Below this many seconds of the check's budget, optional reads are skipped.
MIN_REQUEST_SECONDS = 0.2

_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+\-_()]{0,39}$")


@dataclass
class AppCheck:
    """The verdict of one application check: ``status`` up / down, a short
    ``detail``, the ``latency_ms`` of the reachability request and the
    ``facts`` read (``None`` when nothing was read)."""

    status: str
    detail: str
    latency_ms: float | None = None
    facts: dict[str, Any] | None = None


class AppMonitor(Protocol):
    """One application. A new application is one module with an object of
    this shape, plus its entry in ``netcontrol.integrations.apps.APPS``."""

    key: str
    label: str
    credential_label: str
    credential_required: bool
    # The GitHub repository whose security advisories cover the application.
    advisory_repo: str
    # Component key -> (software tracker platform, label).
    components: dict[str, tuple[str, str]]
    # The component that is the application itself (its tracked device key
    # is ``probe:<id>``; the others are ``probe:<id>:<component>``).
    main_component: str

    def auth_headers(self, credential: str) -> dict[str, str]: ...

    async def check(self, ctx: AppContext) -> AppCheck: ...


@dataclass
class AppContext:
    """One check's connection to an application (see the module text)."""

    base_url: str
    credential: str = ""
    verify: bool = True
    timeout_s: float = 5.0
    budget_s: float = 10.0
    transport: httpx.AsyncBaseTransport | None = None
    auth: Callable[[str], dict[str, str]] | None = None
    inspect: Callable[[httpx.Response], None] | None = None
    started: float = field(default_factory=time.monotonic)
    warnings: list[str] = field(default_factory=list)

    def url(self, path: str) -> str:
        return self.base_url.rstrip("/") + path

    def remaining(self) -> float:
        return self.budget_s - (time.monotonic() - self.started)

    def has_time(self) -> bool:
        return self.remaining() > MIN_REQUEST_SECONDS

    async def get(
        self,
        path: str,
        *,
        auth: bool = True,
        max_bytes: int = JSON_MAX_BYTES,
        first: bool = False,
    ) -> httpx.Response:
        """One GET of ``path`` (with the credential when ``auth`` and one is
        set). ``first``: the reachability request (its certificate is read,
        it has the whole timeout). Raises what ``send_request`` raises."""
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if auth and self.credential and self.auth is not None:
            headers.update(self.auth(self.credential))
        limit = self.timeout_s if first else max(MIN_REQUEST_SECONDS, min(self.timeout_s, self.remaining()))
        return await outbound_http.send_request(
            "GET",
            self.url(path),
            headers=headers,
            verify=self.verify,
            timeout_s=limit,
            total_timeout_s=limit,
            transport=self.transport,
            max_bytes=max_bytes,
            inspect=self.inspect if first else None,
        )

    def clean(self, value: Any, max_len: int = TEXT_MAX) -> str:
        """Short single-line text from an untrusted value (the credential
        removed by value)."""
        if value is None or isinstance(value, (dict, list)):
            return ""
        text = " ".join("".join(ch for ch in str(value) if ord(ch) >= 32 and ord(ch) != 127).split())
        if self.credential and self.credential in text:
            text = text.replace(self.credential, "[redacted]")
        return text[:max_len]

    def warn(self, text: str) -> None:
        if len(self.warnings) < 10:
            self.warnings.append(self.clean(text, 160))


def parse_json(response: httpx.Response) -> Any:
    """The JSON of an answer: an object or a list, else ``None`` (no
    exception for a body that is not JSON)."""
    try:
        data = json.loads(response.content or b"")
    except ValueError:  # UnicodeDecodeError included
        return None
    return data if isinstance(data, (dict, list)) else None


def read_error(exc: BaseException) -> str:
    """Short text for a failed optional read (the reachability request's
    failure is told by ``synthetic_probes.error_detail``)."""
    if isinstance(exc, outbound_http.ResponseTooLargeError):
        return "answer too large"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    return "connection failed"


async def read_object(
    ctx: AppContext,
    path: str,
    what: str,
    *,
    auth: bool = True,
    absent: tuple[int, ...] = (),
    refused: str = "",
) -> dict[str, Any] | None:
    """An optional JSON object read: ``None`` when it cannot be read, with a
    warning unless the answer's status is in ``absent`` (there is no such
    thing on this install: not an error). ``refused``: what a 401 / 403
    means, for the warning."""
    if not ctx.has_time():
        ctx.warn(f"{what} not read: the check's time is used up")
        return None
    try:
        response = await ctx.get(path, auth=auth)
    except Exception as exc:  # noqa: BLE001 - an optional read never fails the check
        ctx.warn(f"{what} not read: {read_error(exc)}")
        return None
    code = response.status_code
    if code in absent:
        return None
    if refused and code in (401, 403):
        ctx.warn(f"{what} not read: {refused} (HTTP {code})")
        return None
    if code != 200:
        ctx.warn(f"{what} not read (HTTP {code})")
        return None
    body = parse_json(response)
    if not isinstance(body, dict):
        ctx.warn(f"{what} not read: the answer is not a JSON object")
        return None
    return body


def clean_version(value: Any) -> str:
    """A version string from an untrusted value, or ``""`` when it does
    not look like one."""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    text = str(value).strip()
    return text if _VERSION_RE.match(text) else ""


def component(
    key: str,
    label: str,
    installed: str,
    latest: str = "",
    update_available: bool | None = None,
    skipped: str = "",
) -> dict[str, Any]:
    """One component of an application (Home Assistant Core, its operating
    system, a Jellyfin server): installed and latest version, and whether
    the application reports an update (``None``: it does not say)."""
    return {
        "key": key,
        "label": label,
        "installed": installed,
        "latest": latest,
        "update_available": update_available,
        "skipped": skipped,
    }


def facts(
    app: str,
    version: str,
    components: list[dict[str, Any]],
    details: list[tuple[str, str]],
    warnings: list[str],
) -> dict[str, Any]:
    """The facts of one check, as the probe stores them (``app_json``)."""
    flags = [c["update_available"] for c in components if c.get("update_available") is not None]
    return {
        "app": app,
        "version": version,
        "update_available": any(flags) if flags else None,
        "components": components,
        "facts": [{"label": label, "value": value} for label, value in details if value != ""],
        "warnings": list(warnings),
    }
