"""REST pollers: user-defined polls of a JSON endpoint whose values are metrics.

A REST poller (``rest_pollers``, **Monitoring > Configure > OID Profiles >
REST pollers**) names a URL, an optional secret sent in one request header,
and up to ``MAX_ENTRIES_PER_POLLER`` entries, each::

    {"path": "$.system.cpu.load", "metric_name": "api_cpu_load",
     "label": "CPU load", "type": "gauge"}

with, optionally, ``"transform"`` (arithmetic on ``x``, as a custom OID's:
``netcontrol.safe_expr``) and, for a path with one ``[*]`` (each item of a
list), ``"label_path"`` (a path inside each item that names its row) and
``"aggregate"`` (``max``, the default, ``min``, ``sum`` or ``avg``: what an
alert rule compares). ``type`` is ``gauge`` (the number at the path; a JSON
true / false is 1 / 0, a numeric text its number), ``counter`` (its change
per second since the previous poll of the host) or ``text`` (shown on the
device page, no metric).

**Paths** (``parse_path``): ``$`` (optional), then ``.name`` /
``["any name"]`` for an object member, ``[n]`` for a list item (``[-1]`` the
last), and at most one ``[*]``. ``label_path`` is relative to the item.

**Which hosts.** A poller applies to the hosts and inventory groups it is
assigned to (at least one is required). The monitoring poll of each such host
that is polled centrally (not by a remote poller: the secret stays on the
central server) fetches the URL once per poller, with ``{address}`` and
``{hostname}`` in it replaced by the host's, so one poller can read the same
API on many devices; a URL without them is fetched once per
``FETCH_REUSE_SECONDS`` and shared by every host it applies to.

**The request.** ``GET`` with ``Accept: application/json`` through
``outbound_http.send_request``: the outbound address guard (``net_guard``)
on every request, the connection pinned to the address it approved, no
redirect followed, at most ``MAX_RESPONSE_BYTES`` read, TLS verified unless
the poller turns it off, ``timeout_seconds`` for the whole exchange. The
secret (stored encrypted, ``secret_enc``) goes in ``auth_header``
(``Authorization`` unless another is named) exactly as typed (for example
``Bearer <token>``); it is never returned by the API and is removed from
every error text kept or logged. A poller's pollers of a host run at once.

**Values.** The metrics are ``custom_<metric_name>``, the namespace of custom
OID profiles (``netcontrol/custom_oids.py``): the poll result's
``custom_metrics`` and ``custom_values`` carry them, so alert rules,
baseline rules, metric samples and charts, and the device page's custom
values take them as they take a custom OID's. A metric name a custom OID of
the host already read, or an earlier poller (id order), took is skipped. A
poller that fails (refused, timed out, not 2xx, not JSON) adds nothing and
never fails the poll; its last outcome is kept in memory (``last_status``)
for the list in the UI.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

import routes.database as db
from routes.crypto import decrypt

from netcontrol import custom_oids, safe_expr
from netcontrol.bounded_map import BoundedDict
from netcontrol.integrations.link_metrics import number
from netcontrol.payload_cache import PayloadCache
from netcontrol.routes.metrics_engine import CUSTOM_METRIC_PREFIX
from netcontrol.routes.outbound_http import delivery_error_text, send_request, tls_verify
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.rest_pollers")

TYPES = ("gauge", "counter", "text")
AGGREGATES = custom_oids.AGGREGATES
MAX_ENTRIES_PER_POLLER = 50
MAX_POLLERS_PER_HOST = 10
MAX_ENTRIES_PER_HOST = 100
MAX_TABLE_ROWS = 200
MAX_VALUES_PER_HOST = 2000
MAX_PATH_LENGTH = 256
MAX_URL_LENGTH = 2000
MAX_SECRET_LENGTH = 4000
MAX_RESPONSE_BYTES = 1024 * 1024
TIMEOUT_RANGE = (1, 30)
DEFAULT_TIMEOUT = 10
DEFAULT_AUTH_HEADER = "Authorization"
# A URL with no placeholder gives every host the same answer: fetched once
# in this many seconds and shared (one sweep of its hosts).
FETCH_REUSE_SECONDS = 20.0
PLACEHOLDERS = ("{address}", "{hostname}")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")
_RESERVED_HEADERS = frozenset({"host", "content-length", "transfer-encoding", "connection", "accept-encoding"})
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,252})$")
_MEMBER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


# ── Paths ────────────────────────────────────────────────────────────────────

# A step of a path: ("key", name), ("index", n) or ("each", None).
Step = tuple[str, Any]


def parse_path(text: str, *, allow_each: bool = True) -> tuple[Step, ...]:
    """The steps of a path expression (see the module docstring);
    ``ValueError`` with the reason when it is not one."""
    if not isinstance(text, str):
        raise ValueError("a path must be text")
    src = text.strip()
    if not src or len(src) > MAX_PATH_LENGTH:
        raise ValueError(f"a path is 1 to {MAX_PATH_LENGTH} characters")
    i = 0
    if src.startswith("$"):
        i = 1
    steps: list[Step] = []
    first = True
    while i < len(src):
        ch = src[i]
        if ch == ".":
            m = _MEMBER_RE.match(src, i + 1)
            if not m:
                raise ValueError(f"a name must follow the dot at character {i + 1}")
            steps.append(("key", m.group(0)))
            i = m.end()
        elif ch == "[":
            end = src.find("]", i)
            if end < 0:
                raise ValueError(f"the bracket at character {i + 1} is not closed")
            inner = src[i + 1 : end].strip()
            if inner == "*":
                if not allow_each:
                    raise ValueError("[*] is not allowed here")
                steps.append(("each", None))
            elif re.fullmatch(r"-?\d{1,6}", inner):
                steps.append(("index", int(inner)))
            elif len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in "\"'":
                steps.append(("key", inner[1:-1]))
            else:
                raise ValueError(f'[{inner}] is not [n], [*] or ["name"]')
            i = end + 1
        elif first and i == 0:
            m = _MEMBER_RE.match(src, i)
            if not m:
                raise ValueError("a path starts with $, a name or a bracket")
            steps.append(("key", m.group(0)))
            i = m.end()
        else:
            raise ValueError(f"unexpected {ch!r} at character {i + 1}")
        first = False
    if sum(1 for kind, _ in steps if kind == "each") > 1:
        raise ValueError("a path has at most one [*]")
    return tuple(steps)


_MISSING = object()


def _walk(doc: Any, steps: Iterable[Step]) -> Any:
    node = doc
    for kind, arg in steps:
        if kind == "key":
            if not isinstance(node, dict) or arg not in node:
                return _MISSING
            node = node[arg]
        elif kind == "index":
            if not isinstance(node, list) or not -len(node) <= arg < len(node):
                return _MISSING
            node = node[arg]
    return node


def select(doc: Any, steps: tuple[Step, ...]) -> Any:
    """The value at ``steps`` (``_MISSING`` when there is none); for a path
    with ``[*]`` the list of ``(row, value, item)``, one per item of the
    list or member of the object there (at most ``MAX_TABLE_ROWS``): the
    row is the item's index or member name, ``item`` what a ``label_path``
    is read from."""
    for n, (kind, _arg) in enumerate(steps):
        if kind == "each":
            base = _walk(doc, steps[:n])
            if isinstance(base, dict):
                items = list(base.items())[:MAX_TABLE_ROWS]
                return [(key, _walk(value, steps[n + 1 :]), value) for key, value in items]
            if not isinstance(base, list):
                return _MISSING
            return [(str(i), _walk(item, steps[n + 1 :]), item) for i, item in enumerate(base[:MAX_TABLE_ROWS])]
    return _walk(doc, steps)


# ── Entries and pollers ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class RestEntry:
    path: str
    metric_name: str
    label: str
    type: str
    label_path: str = ""
    transform: str = ""
    aggregate: str = "max"

    @property
    def metric(self) -> str:
        return CUSTOM_METRIC_PREFIX + self.metric_name

    @property
    def table(self) -> bool:
        return any(kind == "each" for kind, _ in parse_path(self.path))

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "path": self.path,
            "metric_name": self.metric_name,
            "label": self.label,
            "type": self.type,
        }
        if self.table:
            out["aggregate"] = self.aggregate
            if self.label_path:
                out["label_path"] = self.label_path
        if self.transform:
            out["transform"] = self.transform
        return out


def parse_entries(raw: Any) -> list[RestEntry]:
    """The entries of an ``entries_json`` (JSON text or a parsed list);
    ``ValueError`` with the reason when it is not valid."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raise ValueError("Value mappings must be valid JSON") from None
    if not isinstance(raw, list):
        raise ValueError("Value mappings must be a JSON list")
    if not raw:
        raise ValueError("A REST poller needs at least one value mapping")
    if len(raw) > MAX_ENTRIES_PER_POLLER:
        raise ValueError(f"A REST poller holds at most {MAX_ENTRIES_PER_POLLER} value mappings")
    out: list[RestEntry] = []
    seen: set[str] = set()
    for n, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Value mapping {n} must be an object")
        path = item.get("path")
        try:
            steps = parse_path(path)  # type: ignore[arg-type]
        except ValueError as exc:
            raise ValueError(f"Value mapping {n}: path: {exc}") from None
        table = any(kind == "each" for kind, _ in steps)
        metric_name = str(item.get("metric_name") or "").strip()
        if not custom_oids.METRIC_NAME_RE.match(metric_name):
            raise ValueError(
                f"Value mapping {n}: metric_name must be 1 to 48 lower-case letters, digits or "
                "underscores, starting with a letter"
            )
        if metric_name in seen:
            raise ValueError(f"Value mapping {n}: metric_name {metric_name} is used twice")
        seen.add(metric_name)
        label = item.get("label") or ""
        if not isinstance(label, str) or len(label) > custom_oids.MAX_LABEL_LENGTH:
            raise ValueError(
                f"Value mapping {n}: label must be text of at most {custom_oids.MAX_LABEL_LENGTH} characters"
            )
        kind = item.get("type") or "gauge"
        if kind not in TYPES:
            raise ValueError(f"Value mapping {n}: type must be one of {', '.join(TYPES)}")
        label_path = item.get("label_path") or ""
        if label_path:
            if not table:
                raise ValueError(f"Value mapping {n}: label_path names the rows of a path with [*] only")
            try:
                parse_path(label_path, allow_each=False)
            except ValueError as exc:
                raise ValueError(f"Value mapping {n}: label_path: {exc}") from None
        aggregate = item.get("aggregate") or "max"
        if aggregate not in AGGREGATES:
            raise ValueError(f"Value mapping {n}: aggregate must be one of {', '.join(AGGREGATES)}")
        transform = item.get("transform") or ""
        if not isinstance(transform, str):
            raise ValueError(f"Value mapping {n}: transform must be text")
        transform = transform.strip()
        if transform:
            if kind == "text":
                raise ValueError(f"Value mapping {n}: a transform applies to a gauge or a counter only")
            try:
                safe_expr.compile_expr(transform)
            except safe_expr.ExprError as exc:
                raise ValueError(f"Value mapping {n}: transform: {exc}") from None
        out.append(
            RestEntry(
                path=str(path).strip(),
                metric_name=metric_name,
                label=label.strip(),
                type=kind,
                label_path=str(label_path).strip(),
                transform=transform,
                aggregate=aggregate,
            )
        )
    return out


def entries_json(entries: Iterable[RestEntry]) -> str:
    return json.dumps([e.as_dict() for e in entries], indent=2)


def check_url(url: Any) -> str:
    """A poller's URL as it is stored; ``ValueError`` when it is not an
    ``http(s)`` URL with a host (``{address}`` / ``{hostname}`` count as
    one). The outbound address guard judges the address at every fetch."""
    text = str(url or "").strip()
    if not text or len(text) > MAX_URL_LENGTH:
        raise ValueError(f"URL is required, at most {MAX_URL_LENGTH} characters")
    if any(c in text for c in " \r\n\t\x00"):
        raise ValueError("URL must not contain spaces or line breaks")
    braces = re.findall(r"\{[^{}]*\}", text)
    if any(b not in PLACEHOLDERS for b in braces) or text.count("{") != len(braces):
        raise ValueError("URL placeholders are {address} and {hostname} only")
    probe = text.replace("{address}", "192.0.2.1").replace("{hostname}", "host.example.com")
    parts = urlsplit(probe)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError("URL must be an http:// or https:// address with a host")
    if parts.username or parts.password:
        raise ValueError("URL must not hold a user name or password: use the secret header")
    return text


def check_header(name: Any) -> str:
    text = str(name or "").strip() or DEFAULT_AUTH_HEADER
    if not _HEADER_NAME_RE.match(text) or text.lower() in _RESERVED_HEADERS:
        raise ValueError("Secret header must be a valid HTTP header name, such as Authorization or X-API-Key")
    return text


def check_timeout(value: Any) -> int:
    low, high = TIMEOUT_RANGE
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"timeout_seconds must be a whole number from {low} to {high}")
    return value


def uses_placeholders(url: str) -> bool:
    return any(p in url for p in PLACEHOLDERS)


def render_url(url: str, host: Mapping[str, Any]) -> str | None:
    """``url`` with ``{address}`` and ``{hostname}`` replaced by the host's;
    ``None`` when the host has no usable value for one it names."""
    out = url
    if "{address}" in out:
        address = str(host.get("ip_address") or "").strip()
        if not address or not re.fullmatch(r"[0-9A-Fa-f:.]+", address):
            return None
        out = out.replace("{address}", f"[{address}]" if ":" in address else address)
    if "{hostname}" in out:
        hostname = str(host.get("hostname") or "").strip()
        if not _HOSTNAME_RE.match(hostname):
            return None
        out = out.replace("{hostname}", quote(hostname, safe=".-_"))
    return out


@dataclass(frozen=True)
class Poller:
    id: int
    name: str
    url: str
    auth_header: str
    secret_enc: str
    verify_tls: bool
    timeout_seconds: int
    entries: tuple[RestEntry, ...]
    host_ids: frozenset[int] = frozenset()
    group_ids: frozenset[int] = frozenset()

    def applies(self, host_id: int | None, group_id: int | None) -> bool:
        return host_id in self.host_ids or (group_id is not None and group_id in self.group_ids)


def poller_from_row(row: Mapping[str, Any]) -> Poller:
    """A stored row as a ``Poller``; ``ValueError`` when it does not
    validate."""
    return Poller(
        id=int(row["id"]),
        name=str(row.get("name") or ""),
        url=check_url(row.get("url")),
        auth_header=check_header(row.get("auth_header")),
        secret_enc=str(row.get("secret_enc") or ""),
        verify_tls=bool(row.get("verify_tls", 1)),
        timeout_seconds=check_timeout(int(row.get("timeout_seconds") or DEFAULT_TIMEOUT)),
        entries=tuple(parse_entries(row.get("entries_json"))),
        host_ids=custom_oids._ids(row.get("host_ids_json")),
        group_ids=custom_oids._ids(row.get("group_ids_json")),
    )


_CACHE_KEY = "all"
_POLLER_CACHE: PayloadCache[tuple[Poller, ...]] = PayloadCache("rest-pollers", ttl=300.0, max_entries=1)


def clear_cache() -> None:
    """Drop the cached pollers (a poller was created, changed or deleted)."""
    _POLLER_CACHE.clear()
    _FETCHES.clear()


async def _load_pollers() -> tuple[Poller, ...]:
    out: list[Poller] = []
    for row in sorted(await db.list_rest_pollers(), key=lambda r: int(r["id"])):
        if not row.get("enabled"):
            continue
        try:
            out.append(poller_from_row(row))
        except (ValueError, TypeError) as exc:
            LOGGER.warning("REST pollers: poller %s skipped: %s", row.get("id"), redact_value(str(exc)))
    return tuple(out)


async def pollers_for_host(host_id: int, group_id: int | None) -> list[Poller]:
    pollers = await _POLLER_CACHE.get_or_build(_CACHE_KEY, _load_pollers)
    return [p for p in pollers if p.applies(host_id, group_id)][:MAX_POLLERS_PER_HOST]


async def all_entries() -> list[RestEntry]:
    """Every entry of every enabled, valid poller (labels and pruning)."""
    return [e for p in await _POLLER_CACHE.get_or_build(_CACHE_KEY, _load_pollers) for e in p.entries]


# ── Fetch ────────────────────────────────────────────────────────────────────


class FetchError(Exception):
    """A fetch that gave no JSON document; the text names why, never the secret."""


# Last outcome per poller id: {"at": epoch, "ok": bool, "error": str}.
_LAST_STATUS: BoundedDict = BoundedDict(10_000)
# (poller id, url) -> (monotonic time, document) of a URL without placeholders.
_FETCHES: BoundedDict = BoundedDict(1_000)


def last_status(poller_id: int) -> dict[str, Any] | None:
    found = _LAST_STATUS.get(int(poller_id))
    return dict(found) if found else None


def _secret(poller: Poller) -> str:
    if not poller.secret_enc:
        return ""
    try:
        return decrypt(poller.secret_enc)
    except Exception as exc:
        raise FetchError("the stored secret does not decrypt; enter it again") from exc


async def fetch(poller: Poller, url: str, *, transport: Any = None) -> tuple[int, Any]:
    """GET ``url`` for ``poller`` and return ``(status, document)``;
    ``FetchError`` when there is no JSON document to read."""
    secret = _secret(poller)
    headers = {"Accept": "application/json"}
    if secret:
        headers[poller.auth_header] = secret
    try:
        response = await send_request(
            "GET",
            url,
            headers=headers,
            verify=tls_verify(poller.verify_tls),
            timeout_s=float(poller.timeout_seconds),
            total_timeout_s=float(poller.timeout_seconds),
            max_bytes=MAX_RESPONSE_BYTES,
            transport=transport,
        )
    except Exception as exc:
        raise FetchError(delivery_error_text(exc, [secret] if secret else [])) from None
    if not 200 <= response.status_code < 300:
        raise FetchError(f"the endpoint answered HTTP {response.status_code}")
    try:
        return response.status_code, json.loads(response.content or b"")
    except ValueError:
        raise FetchError("the answer is not JSON") from None


# A transport tests put in place of the network (``httpx.MockTransport``).
TRANSPORT: Any = None


async def _document(poller: Poller, url: str) -> Any:
    shared = not uses_placeholders(poller.url)
    key = (poller.id, url)
    now = time.monotonic()
    if shared:
        cached = _FETCHES.get(key)
        if cached is not None and now - cached[0] < FETCH_REUSE_SECONDS:
            return cached[1]
    try:
        _status, doc = await fetch(poller, url, transport=TRANSPORT)
    except FetchError as exc:
        _LAST_STATUS[poller.id] = {"at": time.time(), "ok": False, "error": str(exc)}
        raise
    _LAST_STATUS[poller.id] = {"at": time.time(), "ok": True, "error": ""}
    if shared:
        _FETCHES[key] = (now, doc)
    return doc


# ── Values ───────────────────────────────────────────────────────────────────

# (host_id, metric, row) -> (count, monotonic time) for counter rates.
_COUNTERS: BoundedDict = BoundedDict(200_000)


def _scalar_number(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return 1.0 if raw else 0.0
    if isinstance(raw, str):
        return number(raw.strip())
    return number(raw)


def _text(raw: Any) -> str | None:
    if raw is _MISSING or raw is None or isinstance(raw, (dict, list)):
        return None
    if isinstance(raw, bool):
        return "true" if raw else "false"
    return str(raw)[: custom_oids.MAX_TEXT_LENGTH]


def value_of(
    host_id: int, entry: RestEntry, row: str, raw: Any, now: float, *, rates: bool = True
) -> tuple[float | None, str | None]:
    """``(number, text)`` of one value; ``(None, None)`` for nothing to
    store. With ``rates`` off (a test fetch) a counter gives the count."""
    if entry.type == "text":
        return None, _text(raw)
    value = None if raw is _MISSING else _scalar_number(raw)
    if entry.type == "counter" and rates:
        key = (host_id, entry.metric, row)
        if value is None or value < 0:
            _COUNTERS.pop(key, None)
            return None, None
        previous = _COUNTERS.get(key)
        _COUNTERS[key] = (value, now)
        if previous is None:
            return None, None
        elapsed = now - previous[1]
        # A JSON counter has no known width: a drop is a reset, never a wrap.
        delta = value - previous[0]
        if elapsed <= 0 or delta < 0:
            return None, None
        value = delta / elapsed
    if value is None:
        return None, None
    if entry.transform:
        value = custom_oids._compiled(entry.transform).evaluate(value)
    if value is None or not math.isfinite(value):
        return None, None
    return float(value), None


def read_document(
    host_id: int,
    entries: Iterable[RestEntry],
    doc: Any,
    now: float,
    read: custom_oids.CustomRead,
    *,
    rates: bool = True,
) -> list[str]:
    """Add the values of ``entries`` in ``doc`` to ``read``; the metrics
    whose path found nothing."""
    missing: list[str] = []
    for entry in entries:
        steps = parse_path(entry.path)
        found = select(doc, steps)
        if found is _MISSING:
            missing.append(entry.metric)
            continue
        if not entry.table:
            num, text = value_of(host_id, entry, "", found, now, rates=rates)
            if num is None and text is None:
                if not (entry.type == "counter" and rates):
                    missing.append(entry.metric)
                continue
            read.values.append([entry.metric, "", num, text])
            if num is not None:
                read.metrics[entry.metric] = num
            continue
        label_steps = parse_path(entry.label_path, allow_each=False) if entry.label_path else ()
        labels = {}
        for index, _value, item in found:
            label = _text(_walk(item, label_steps)) if label_steps else None
            labels[index] = label
        names = custom_oids.row_names(labels, {k: v for k, v in labels.items() if v})
        numbers: list[float] = []
        for index, value, _item in found:
            if value is _MISSING:
                continue
            num, text = value_of(host_id, entry, names[index], value, now, rates=rates)
            if num is None and text is None:
                continue
            read.values.append([entry.metric, names[index], num, text])
            if num is not None:
                numbers.append(num)
        if not numbers and entry.type != "text" and not (entry.type == "counter" and rates):
            missing.append(entry.metric)
        total = custom_oids.aggregate(numbers, entry.aggregate)
        if total is not None:
            read.metrics[entry.metric] = total
    return missing


async def _read_poller(host: Mapping[str, Any], poller: Poller, entries: list[RestEntry]) -> custom_oids.CustomRead:
    read = custom_oids.CustomRead()
    url = render_url(poller.url, host)
    if url is None:
        _LAST_STATUS[poller.id] = {"at": time.time(), "ok": False, "error": "a host has no address or name for the URL"}
        return read
    try:
        doc = await _document(poller, url)
    except FetchError as exc:
        LOGGER.warning("REST pollers: poller %s for host %s: %s", poller.id, host.get("id"), redact_value(str(exc)))
        return read
    read_document(int(host["id"]), entries, doc, time.monotonic(), read)
    return read


async def add_to_poll(host: Mapping[str, Any], result: dict[str, Any]) -> None:
    """Read the REST pollers that apply to ``host`` and add their values to
    the poll ``result`` (``custom_metrics``, ``custom_values``), after the
    custom OIDs it already holds. Never raises."""
    try:
        group_id = host.get("group_id")
        pollers = await pollers_for_host(int(host["id"]), group_id if isinstance(group_id, int) else None)
        if not pollers:
            return
        taken = {str(v[0]) for v in result.get("custom_values") or []} | set(result.get("custom_metrics") or {})
        plans: list[tuple[Poller, list[RestEntry]]] = []
        count = 0
        for poller in pollers:
            chosen = []
            for entry in poller.entries:
                if entry.metric in taken or count >= MAX_ENTRIES_PER_HOST:
                    continue
                taken.add(entry.metric)
                chosen.append(entry)
                count += 1
            if chosen:
                plans.append((poller, chosen))
        reads = await asyncio.gather(*(_read_poller(host, p, e) for p, e in plans))
        metrics = dict(result.get("custom_metrics") or {})
        values = list(result.get("custom_values") or [])
        for read in reads:
            metrics.update(read.metrics)
            values.extend(read.values)
        del values[MAX_VALUES_PER_HOST:]
        if metrics:
            result["custom_metrics"] = metrics
        if values:
            result["custom_values"] = values
    except Exception as exc:
        LOGGER.warning("REST pollers: read of host %s failed: %s", host.get("id"), redact_value(str(exc)))


async def test_poller(poller: Poller, host: Mapping[str, Any], *, transport: Any = None) -> dict[str, Any]:
    """One fetch for ``host`` that stores nothing: the URL fetched, the
    values found (a counter's count, not its rate) and the metrics whose
    path found nothing, or the error."""
    url = render_url(poller.url, host)
    if url is None:
        return {"url": "", "ok": False, "error": "The device has no address or name for the URL", "values": []}
    try:
        status, doc = await fetch(poller, url, transport=transport if transport is not None else TRANSPORT)
    except FetchError as exc:
        return {"url": url, "ok": False, "error": str(exc), "values": []}
    read = custom_oids.CustomRead()
    missing = read_document(int(host["id"]), poller.entries, doc, time.monotonic(), read, rates=False)
    return {"url": url, "ok": True, "status": status, "values": read.values, "missing": missing, "error": ""}
