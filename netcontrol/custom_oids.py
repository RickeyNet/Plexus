"""Custom OID profiles: extra SNMP objects the monitoring poll reads.

A profile (``custom_oid_profiles``, **Monitoring > Configure > OID
Profiles**) names up to ``MAX_ENTRIES_PER_PROFILE`` entries, each::

    {"oid": "1.3.6.1.2.1.6.9.0", "metric_name": "tcp_current_estab",
     "label": "TCP connections", "type": "gauge"}

with, optionally:

- ``"table": true``: ``oid`` is a table column, walked; each row is a value
  of its own, named by the row's value of ``label_oid`` (another column of
  the same table, such as ``ifDescr``) or else by its index. At most
  ``MAX_TABLE_ROWS`` rows. An alert rule on the metric compares the
  ``aggregate`` of the rows (``max``, the default, ``min``, ``sum`` or
  ``avg``); a chart shows each row.
- ``"transform"``: an arithmetic expression over ``x``, the number read
  (``x / 100``, ``x * 8 / 1000000``), checked and evaluated by
  ``netcontrol.safe_expr`` (no ``eval``); a gauge's or a counter's value
  (after the rate) only.
- ``"type"``: ``gauge`` (the number read), ``counter`` (its change per
  second since the previous poll of the host, from the second poll on and
  again after a restart or a reset), ``enum`` (a number with names:
  ``"enum": {"1": "up", "2": "down"}``, from the MIB when the OID was picked
  by name; the number is the metric, the name is shown) or ``text`` (the
  text read, shown on the device and not a metric).

The ``oid`` and ``label_oid`` may be written as names of uploaded MIB
objects (``IF-MIB::ifHCInOctets``, ``sysUpTime.0``): ``resolve_names``
turns them into numbers before the entries are checked and stored.

Which profiles apply to a host (``profile_applies``):

- a profile assigned to **hosts or inventory groups** applies to those
  hosts only, still narrowed by its device type or vendor when it has one;
- a profile with a **device type** applies to every host whose device type
  contains it (case-insensitive), as the built-in vendor OIDs match;
- else a profile with a **vendor** applies to every host whose vendor OID
  set (the built-in map, or an admin's vendor OID override) has that vendor
  (case-insensitive: ``Cisco``, ``Juniper``, ``Generic``...);
- else the profile applies to every host polled over SNMP.

The poll GETs the scalar instances of the profiles that apply, in requests
of ``snmp_health.OIDS_PER_GET``, and walks each table column (and its label
column), in the SNMP session it already has; at most ``MAX_OIDS_PER_HOST``
entries per host (profiles in id order; a metric name a profile earlier in
that order already took is skipped), ``MAX_TABLES_PER_HOST`` of them tables.
After the profiles come the special readings of the device type's
definition (``netcontrol/device_definitions``), under the same limits.
A remote poller gets the entries of each of its hosts with its work
(``entries_json``) and reads them the same way. An instance the device does
not have, or a value of the wrong kind, is skipped; a request the device
does not answer ends the custom read of that poll. None of it ever fails
the poll.

The poll result carries ``custom_metrics`` (``{metric: number}``: what an
alert rule compares) and ``custom_values`` (``[[metric, row, number,
text]]``: every value, each table row's too). The samples
(``metrics_engine``) are each numeric value, a table row's with the label
``{"row": <row>}``; the latest values per host are kept in
``custom_oid_values`` for the device page.

A stored profile that does not validate (``parse_entries``) is skipped by
the poll; the API refuses to save one. The profiles are cached for
``_CACHE_TTL`` seconds, and the cache is cleared whenever one is created,
changed or deleted, so a poll costs no query per host for them.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import routes.database as db

from netcontrol import safe_expr, snmp_health, snmp_mibs
from netcontrol.bounded_map import BoundedDict
from netcontrol.integrations.link_metrics import number
from netcontrol.payload_cache import PayloadCache
from netcontrol.routes.metrics_engine import CUSTOM_METRIC_PREFIX, _counter_delta
from netcontrol.routes.snmp import _snmp_str, snmp_int
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.custom_oids")

TYPES = ("gauge", "counter", "enum", "text")
NUMERIC_TYPES = ("gauge", "counter", "enum")
AGGREGATES = ("max", "min", "sum", "avg")
MAX_ENTRIES_PER_PROFILE = 50
MAX_OIDS_PER_HOST = 100
MAX_TABLES_PER_HOST = 10
MAX_TABLE_ROWS = 200
MAX_VALUES_PER_HOST = 2000
MAX_LABEL_LENGTH = 100
MAX_OID_LENGTH = 256
MAX_TEXT_LENGTH = 255
MAX_ROW_LENGTH = 100
MAX_ENUM_VALUES = 64
MAX_ASSIGNED = 500
# Lower-case letters, digits and underscores, starting with a letter.
METRIC_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
# Dotted numeric, at least two arcs (a leading dot is accepted and dropped).
OID_RE = re.compile(r"^[0-2](?:\.\d{1,10}){1,127}$")
# A walk of one column capped at a number of rows: its rows and whether it
# ran to its end (the poll's ``_walk_table``).
WalkTable = Callable[[str, int], Awaitable[tuple[dict, bool]]]
# The host key a remote poller's work puts the entries of a host under.
REMOTE_ENTRIES_KEY = "custom_oid_entries"


@dataclass(frozen=True)
class OidEntry:
    oid: str
    metric_name: str
    label: str
    type: str
    table: bool = False
    label_oid: str = ""
    transform: str = ""
    enum: Mapping[str, str] = field(default_factory=dict)
    aggregate: str = "max"

    @property
    def metric(self) -> str:
        """The stored metric (and alert rule metric) name."""
        return CUSTOM_METRIC_PREFIX + self.metric_name

    @property
    def numeric(self) -> bool:
        return self.type in NUMERIC_TYPES

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"oid": self.oid, "metric_name": self.metric_name, "label": self.label, "type": self.type}
        if self.table:
            out["table"] = True
            out["aggregate"] = self.aggregate
            if self.label_oid:
                out["label_oid"] = self.label_oid
        if self.transform:
            out["transform"] = self.transform
        if self.enum:
            out["enum"] = dict(self.enum)
        return out


@dataclass(frozen=True)
class Profile:
    id: int
    vendor: str
    device_type: str
    entries: tuple[OidEntry, ...]
    host_ids: frozenset[int] = frozenset()
    group_ids: frozenset[int] = frozenset()


# Every valid stored profile, under one key, built by one query.
_CACHE_TTL = 300.0  # seconds
_CACHE_KEY = "all"
_PROFILE_CACHE: PayloadCache[tuple[Profile, ...]] = PayloadCache("custom-oid-profiles", ttl=_CACHE_TTL, max_entries=1)

# (host_id, metric, instance oid) -> (counter value, monotonic time it was
# read): the previous reading of each counter, for the per-second rate. In
# memory: the first poll after a restart only records the reading.
_COUNTERS: BoundedDict = BoundedDict(200_000)


def is_custom_metric(metric: str) -> bool:
    """Whether ``metric`` is a well-formed custom metric name
    (``custom_<metric_name>``)."""
    return metric.startswith(CUSTOM_METRIC_PREFIX) and bool(METRIC_NAME_RE.match(metric[len(CUSTOM_METRIC_PREFIX) :]))


def _oid(item: dict, key: str, n: int, *, required: bool = True) -> str:
    oid = str(item.get(key) or "").strip().removeprefix(".")
    if not oid and not required:
        return ""
    if len(oid) > MAX_OID_LENGTH or not OID_RE.match(oid):
        raise ValueError(
            f"OID mapping {n}: {key} must be a dotted numeric OID such as 1.3.6.1.2.1.1.3.0, "
            "or the name of an object of an uploaded MIB"
        )
    return oid


def _enum(raw: Any, n: int) -> dict[str, str]:
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_ENUM_VALUES:
        raise ValueError(f"OID mapping {n}: enum must be an object of at most {MAX_ENUM_VALUES} number: name pairs")
    out: dict[str, str] = {}
    for key, name in raw.items():
        if not re.fullmatch(r"-?\d{1,10}", str(key)) or not isinstance(name, str) or not 0 < len(name) <= 64:
            raise ValueError(f"OID mapping {n}: enum must map whole numbers to names of at most 64 characters")
        out[str(int(key))] = name.strip()
    return out


def parse_entries(raw: Any, *, most: int = MAX_ENTRIES_PER_PROFILE) -> list[OidEntry]:
    """The entries of an ``oids_json`` (a JSON text or an already parsed
    list); ``ValueError`` with the reason when it is not valid. ``most``:
    how many the list may hold (a profile's; a remote poller's work holds
    all those of a host, ``MAX_OIDS_PER_HOST``)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raise ValueError("OID mappings must be valid JSON") from None
    if not isinstance(raw, list):
        raise ValueError("OID mappings must be a JSON list")
    if len(raw) > most:
        raise ValueError(f"A profile holds at most {most} OID mappings")
    entries: list[OidEntry] = []
    seen: set[str] = set()
    for n, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"OID mapping {n} must be an object")
        oid = _oid(item, "oid", n)
        metric_name = str(item.get("metric_name") or "").strip()
        if not METRIC_NAME_RE.match(metric_name):
            raise ValueError(
                f"OID mapping {n}: metric_name must be 1 to 48 lower-case letters, digits or "
                "underscores, starting with a letter"
            )
        if metric_name in seen:
            raise ValueError(f"OID mapping {n}: metric_name {metric_name} is used twice")
        seen.add(metric_name)
        label = item.get("label") or ""
        if not isinstance(label, str) or len(label) > MAX_LABEL_LENGTH:
            raise ValueError(f"OID mapping {n}: label must be text of at most {MAX_LABEL_LENGTH} characters")
        kind = item.get("type") or "gauge"
        if kind not in TYPES:
            raise ValueError(f"OID mapping {n}: type must be one of {', '.join(TYPES)}")
        table = item.get("table", False)
        if not isinstance(table, bool):
            raise ValueError(f"OID mapping {n}: table must be true or false")
        label_oid = _oid(item, "label_oid", n, required=False)
        if label_oid and not table:
            raise ValueError(f"OID mapping {n}: label_oid names the rows of a table entry only")
        aggregate = item.get("aggregate") or "max"
        if aggregate not in AGGREGATES:
            raise ValueError(f"OID mapping {n}: aggregate must be one of {', '.join(AGGREGATES)}")
        transform = item.get("transform") or ""
        if not isinstance(transform, str):
            raise ValueError(f"OID mapping {n}: transform must be text")
        transform = transform.strip()
        if transform:
            if kind not in ("gauge", "counter"):
                raise ValueError(f"OID mapping {n}: a transform applies to a gauge or a counter only")
            try:
                safe_expr.compile_expr(transform)
            except safe_expr.ExprError as exc:
                raise ValueError(f"OID mapping {n}: transform: {exc}") from None
        enum = _enum(item.get("enum"), n)
        if enum and kind != "enum":
            raise ValueError(f"OID mapping {n}: enum names the numbers of an enum entry only")
        entries.append(
            OidEntry(
                oid=oid,
                metric_name=metric_name,
                label=label.strip(),
                type=kind,
                table=table,
                label_oid=label_oid,
                transform=transform,
                enum=enum,
                aggregate=aggregate,
            )
        )
    return entries


def entries_json(entries: Iterable[OidEntry]) -> str:
    """Validated entries as the ``oids_json`` that is stored."""
    return json.dumps([e.as_dict() for e in entries], indent=2)


async def resolve_names(raw: Any) -> Any:
    """``raw`` (an ``oids_json`` text or list) with each ``oid`` and
    ``label_oid`` written as a name of an uploaded MIB object replaced by
    its number, and an ``enum`` entry with no names given the MIB's;
    ``ValueError`` for a name no uploaded MIB has. Anything else is left for
    ``parse_entries`` to judge."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            return raw
    if not isinstance(raw, list):
        return raw
    out: list = []
    for n, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            out.append(item)
            continue
        item = dict(item)
        for key in ("oid", "label_oid"):
            value = str(item.get(key) or "").strip()
            if not value or OID_RE.match(value.removeprefix(".")):
                continue
            found = await snmp_mibs.resolve_name(value)
            if found is None:
                raise ValueError(f"OID mapping {n}: {key} {value} is not an object of an uploaded MIB")
            item[key] = found["oid"]
            if key == "oid" and item.get("type") == "enum" and not item.get("enum") and found.get("enums"):
                item["enum"] = dict(found["enums"])
        out.append(item)
    return out


def _ids(raw: Any) -> frozenset[int]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            return frozenset()
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(int(i) for i in raw if isinstance(i, int) and not isinstance(i, bool) and i > 0)


def parse_ids(raw: Any, what: str) -> list[int]:
    """A list of host or group ids as it is stored; ``ValueError`` when it
    is not a list of at most ``MAX_ASSIGNED`` positive whole numbers."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_ASSIGNED:
        raise ValueError(f"{what} must be a list of at most {MAX_ASSIGNED} ids")
    if any(not isinstance(i, int) or isinstance(i, bool) or i <= 0 for i in raw):
        raise ValueError(f"{what} must hold ids (positive whole numbers)")
    return sorted(set(raw))


def profile_applies(
    profile: Profile, device_type: str, vendor: str, host_id: int | None = None, group_id: int | None = None
) -> bool:
    """Whether ``profile`` applies to a host (its id and inventory group)
    of ``device_type`` whose vendor OID set has ``vendor`` (see the module
    docstring)."""
    if profile.host_ids or profile.group_ids:
        if host_id not in profile.host_ids and group_id not in profile.group_ids:
            return False
    wanted_type = profile.device_type.strip().lower()
    if wanted_type:
        return wanted_type in (device_type or "").lower()
    wanted_vendor = profile.vendor.strip().lower()
    if wanted_vendor:
        return wanted_vendor == (vendor or "").strip().lower()
    return True


def clear_cache() -> None:
    """Drop the cached profiles. Called when a profile is created, changed
    or deleted."""
    _PROFILE_CACHE.clear()


async def _load_profiles() -> tuple[Profile, ...]:
    profiles: list[Profile] = []
    for row in sorted(await db.get_custom_oid_profiles(), key=lambda r: int(r["id"])):
        try:
            entries = parse_entries(row.get("oids_json"))
        except ValueError as exc:
            LOGGER.warning("custom OIDs: profile %s skipped: %s", row.get("id"), redact_value(str(exc)))
            continue
        if entries:
            profiles.append(
                Profile(
                    id=int(row["id"]),
                    vendor=str(row.get("vendor") or ""),
                    device_type=str(row.get("device_type") or ""),
                    entries=tuple(entries),
                    host_ids=_ids(row.get("host_ids_json")),
                    group_ids=_ids(row.get("group_ids_json")),
                )
            )
    return tuple(profiles)


async def entries_for_host(
    device_type: str, vendor: str, host_id: int | None = None, group_id: int | None = None
) -> list[OidEntry]:
    """The entries the poll reads from a host: those of the profiles that
    apply, then the readings of the device type's definition
    (``netcontrol/device_definitions``), one per metric name, at most
    ``MAX_OIDS_PER_HOST`` and ``MAX_TABLES_PER_HOST`` tables. The profiles
    come first, so a profile's entry beats a definition's reading of the
    same metric name and a host at its limit reads what its profiles
    say."""
    profiles = await _PROFILE_CACHE.get_or_build(_CACHE_KEY, _load_profiles)
    chosen: list[OidEntry] = []
    taken: set[str] = set()
    tables = 0
    for profile in profiles:
        if not profile_applies(profile, device_type, vendor, host_id, group_id):
            continue
        for entry in profile.entries:
            if entry.metric_name in taken:
                continue
            if len(chosen) >= MAX_OIDS_PER_HOST:
                return chosen
            if entry.table:
                if tables >= MAX_TABLES_PER_HOST:
                    continue
                tables += 1
            taken.add(entry.metric_name)
            chosen.append(entry)
    for entry in _definition_readings(device_type):
        if entry.metric_name in taken:
            continue
        if len(chosen) >= MAX_OIDS_PER_HOST:
            break
        if entry.table:
            if tables >= MAX_TABLES_PER_HOST:
                continue
            tables += 1
        taken.add(entry.metric_name)
        chosen.append(entry)
    return chosen


def _definition_readings(device_type: str) -> tuple[OidEntry, ...]:
    """The special readings of the device type's definition; none when it
    has no definition."""
    # device_definitions imports this module (its readings are OidEntry).
    from netcontrol import device_definitions  # noqa: PLC0415

    definition = device_definitions.definition_for(device_type)
    return definition.readings if definition is not None else ()


# ── Values ───────────────────────────────────────────────────────────────────


def _missing(raw: Any) -> bool:
    """No value: none, or a pysnmp sentinel (NoSuchInstance ...)."""
    return raw is None or (_snmp_str(raw) == "" and str(raw).strip() != "")


def _text(raw: Any) -> str | None:
    if _missing(raw):
        return None
    return _snmp_str(raw)[:MAX_TEXT_LENGTH]


def value_of(host_id: int, entry: OidEntry, instance: str, raw: Any, now: float) -> tuple[float | None, str | None]:
    """``(number, text)`` of one answer: a gauge's number (transformed), a
    counter's change per second since its previous reading (none at the
    first reading or after a reset), an enum's number and name, a text's
    text; ``(None, None)`` when there is nothing to store."""
    if _missing(raw):
        if entry.type == "counter":
            _COUNTERS.pop((host_id, entry.metric, instance), None)
        return None, None
    if entry.type == "text":
        return None, _text(raw)
    if entry.type == "enum":
        code = snmp_int(raw)
        if code is None:
            return None, None
        return float(code), entry.enum.get(str(code), str(code))
    value: float | None
    if entry.type == "gauge":
        value = number(_snmp_str(raw))
    else:
        key = (host_id, entry.metric, instance)
        count = snmp_int(raw)
        if count is None or count < 0:
            _COUNTERS.pop(key, None)
            return None, None
        previous = _COUNTERS.get(key)
        _COUNTERS[key] = (count, now)
        if previous is None:
            return None, None
        elapsed = now - previous[1]
        delta = _counter_delta(previous[0], count)
        if elapsed <= 0 or delta is None:
            return None, None
        value = delta / elapsed
    if value is None:
        return None, None
    if entry.transform:
        value = _compiled(entry.transform).evaluate(value)
    if value is None or not math.isfinite(value):
        return None, None
    return value, None


@lru_cache(maxsize=512)
def _compiled(text: str) -> safe_expr.Expr:
    return safe_expr.compile_expr(text)


def aggregate(values: list[float], how: str) -> float | None:
    if not values:
        return None
    if how == "min":
        return min(values)
    if how == "sum":
        return sum(values)
    if how == "avg":
        return sum(values) / len(values)
    return max(values)


def _rows(column: Mapping[str, Any], base: str) -> dict[str, Any]:
    """``{index: value}`` of a walked column under ``base``."""
    prefix = base + "."
    out: dict[str, Any] = {}
    for oid, value in column.items():
        oid = str(oid).lstrip(".")
        if oid.startswith(prefix):
            out[oid[len(prefix) :]] = value
    return out


def row_names(indexes: Iterable[str], labels: Mapping[str, Any]) -> dict[str, str]:
    """``{index: row name}``: the row's label (bounded) when it has one,
    else its index; a label two rows share gets the index after it."""
    named = {}
    for index in indexes:
        text = _text(labels.get(index)) if index in labels else None
        named[index] = (text or "").strip()[:MAX_ROW_LENGTH] or index
    counts: dict[str, int] = {}
    for name in named.values():
        counts[name] = counts.get(name, 0) + 1
    return {
        index: (f"{name} ({index})"[:MAX_ROW_LENGTH] if counts[name] > 1 and name != index else name)
        for index, name in named.items()
    }


@dataclass
class CustomRead:
    metrics: dict[str, float] = field(default_factory=dict)
    values: list[list] = field(default_factory=list)

    def result(self) -> dict[str, Any]:
        """The poll result keys of the read (none when nothing was read)."""
        out: dict[str, Any] = {}
        if self.metrics:
            out["custom_metrics"] = self.metrics
        if self.values:
            out["custom_values"] = self.values
        return out


def scalar_values(
    host_id: int, entries: Iterable[OidEntry], answers: Mapping[str, Any], now: float, read: CustomRead
) -> None:
    """Add the values of the scalar ``entries`` from one GET's ``answers``
    (keyed by OID without a leading dot) to ``read``."""
    for entry in entries:
        num, text = value_of(host_id, entry, entry.oid, answers.get(entry.oid), now)
        if num is None and text is None:
            continue
        read.values.append([entry.metric, "", num, text])
        if num is not None:
            read.metrics[entry.metric] = num


async def _read_table(host_id: int, entry: OidEntry, walk_table: WalkTable, now: float, read: CustomRead) -> None:
    column, complete = await walk_table(entry.oid, MAX_TABLE_ROWS)
    if not complete and len(column) < MAX_TABLE_ROWS:
        return  # cut short by a timeout: no rows rather than some
    rows = _rows(column, entry.oid)
    if not rows:
        return
    labels: Mapping[str, Any] = {}
    if entry.label_oid:
        label_column, _complete = await walk_table(entry.label_oid, MAX_TABLE_ROWS)
        labels = _rows(label_column, entry.label_oid)
    names = row_names(rows, labels)
    numbers: list[float] = []
    for index, raw in rows.items():
        num, text = value_of(host_id, entry, f"{entry.oid}.{index}", raw, now)
        if num is None and text is None:
            continue
        read.values.append([entry.metric, names[index], num, text])
        if num is not None:
            numbers.append(num)
    total = aggregate(numbers, entry.aggregate)
    if total is not None:
        read.metrics[entry.metric] = total


async def read_entries(
    host_id: int, entries: list[OidEntry], get: snmp_health.Get, walk_table: WalkTable | None
) -> dict[str, Any]:
    """Read ``entries`` from a host with the poll's ``get`` and
    ``walk_table`` and return the poll result keys (``custom_metrics``,
    ``custom_values``); ``{}`` when nothing was read. Never raises."""
    read = CustomRead()
    try:
        if not entries:
            return {}
        now = time.monotonic()
        scalars = [e for e in entries if not e.table]
        if scalars:
            answers = await snmp_health.get_all(get, [e.oid for e in scalars])
            if answers is None:
                return read.result()
            scalar_values(host_id, scalars, answers, now, read)
        if walk_table is not None:
            for entry in (e for e in entries if e.table):
                await _read_table(host_id, entry, walk_table, now, read)
                if len(read.values) >= MAX_VALUES_PER_HOST:
                    del read.values[MAX_VALUES_PER_HOST:]
                    break
    except Exception as exc:
        LOGGER.warning("custom OIDs: read of host %s failed: %s", host_id, redact_value(str(exc)))
    return read.result()


async def read_for_host(
    host: Mapping[str, Any],
    device_type: str,
    vendor: str,
    get: snmp_health.Get,
    walk_table: WalkTable | None = None,
) -> dict[str, Any]:
    """Read the custom OIDs that apply to ``host``: those a remote poller's
    work gave it (``REMOTE_ENTRIES_KEY``), else those of the profiles that
    apply. The poll result keys; ``{}`` when none apply or none answered.
    Never raises."""
    host_id = int(host["id"])
    try:
        remote = host.get(REMOTE_ENTRIES_KEY)
        if remote is not None:
            entries = list(remote)
        else:
            group_id = host.get("group_id")
            entries = await entries_for_host(
                device_type, vendor, host_id, int(group_id) if isinstance(group_id, int) else None
            )
    except Exception as exc:
        LOGGER.warning("custom OIDs: entries of host %s not read: %s", host_id, redact_value(str(exc)))
        return {}
    return await read_entries(host_id, entries, get, walk_table)


# ── A remote poller's values, and what is stored ─────────────────────────────


def clean_remote(metrics: Any, values: Any) -> dict[str, Any]:
    """A remote poller's ``custom_metrics`` and ``custom_values`` rebuilt with
    every metric name well formed, every number finite and every text
    bounded; ``ValueError`` for one of the wrong shape."""
    out: dict[str, Any] = {}
    if metrics is not None:
        if not isinstance(metrics, dict) or len(metrics) > MAX_OIDS_PER_HOST:
            raise ValueError(f"custom_metrics must be an object of at most {MAX_OIDS_PER_HOST} metrics")
        clean: dict[str, float] = {}
        for metric, value in metrics.items():
            if not isinstance(metric, str) or not is_custom_metric(metric):
                raise ValueError("custom_metrics holds a metric that is not a custom one")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError("custom_metrics holds a value that is not a finite number")
            clean[metric] = float(value)
        if clean:
            out["custom_metrics"] = clean
    if values is not None:
        if not isinstance(values, list) or len(values) > MAX_VALUES_PER_HOST:
            raise ValueError(f"custom_values must be a list of at most {MAX_VALUES_PER_HOST} values")
        rows: list[list] = []
        for item in values:
            if not isinstance(item, list) or len(item) != 4:
                raise ValueError("custom_values holds a value that is not [metric, row, number, text]")
            metric, row, num, text = item
            if not isinstance(metric, str) or not is_custom_metric(metric) or not isinstance(row, str):
                raise ValueError("custom_values holds a value of a metric that is not a custom one")
            if num is not None and (
                isinstance(num, bool) or not isinstance(num, (int, float)) or not math.isfinite(num)
            ):
                raise ValueError("custom_values holds a number that is not finite")
            if text is not None and not isinstance(text, str):
                raise ValueError("custom_values holds a text that is not text")
            rows.append(
                [
                    metric,
                    row[:MAX_ROW_LENGTH],
                    float(num) if num is not None else None,
                    text[:MAX_TEXT_LENGTH] if text is not None else None,
                ]
            )
        if rows:
            out["custom_values"] = rows
    return out


def sample_rows(host_id: int, poll_result: Mapping[str, Any]) -> list[tuple[int, str, str, float]]:
    """The metric samples of a poll's custom values: each number, a table
    row's labelled ``{"row": <row>}``. A result of before table support
    (``custom_metrics`` alone) gives its metrics."""
    values = poll_result.get("custom_values")
    if values is None:
        return [(host_id, m, "{}", float(v)) for m, v in (poll_result.get("custom_metrics") or {}).items()]
    rows = []
    for metric, row, num, _text in values:
        if num is None:
            continue
        labels = json.dumps({"row": row}, sort_keys=True) if row else "{}"
        rows.append((host_id, metric, labels, float(num)))
    return rows


def labels_by_metric(entries: Iterable[OidEntry]) -> dict[str, str]:
    return {e.metric: e.label for e in entries}


# Hosts whose latest custom values were stored by this process: a poll of
# any other host that read none writes nothing.
_STORED: BoundedDict = BoundedDict(100_000)


async def store_latest(host_id: int, poll_result: Mapping[str, Any], read_at: str | None = None) -> None:
    """Keep a poll's custom values as the host's latest
    (``custom_oid_values``), for the device page. An ok poll that read none
    clears those this process stored before."""
    values = poll_result.get("custom_values")
    if values is None:
        if poll_result.get("poll_status") != "ok" or _STORED.pop(host_id, None) is None:
            return
        values = []
    else:
        _STORED[host_id] = True
    labels: dict[str, str] = {}
    try:
        for profile in await _PROFILE_CACHE.get_or_build(_CACHE_KEY, _load_profiles):
            for entry in profile.entries:
                labels.setdefault(entry.metric, entry.label)
        # The REST pollers' values share this store (netcontrol/rest_pollers.py).
        from netcontrol import rest_pollers

        for rest_entry in await rest_pollers.all_entries():
            labels.setdefault(rest_entry.metric, rest_entry.label)
    except Exception:  # nosec B110 - a label is only shown; the values still store
        labels = {}
    rows = [(metric, row, labels.get(metric, ""), num, text) for metric, row, num, text in values]
    await db.replace_custom_oid_values(host_id, rows, read_at)


async def prune_values() -> int:
    """Drop the stored latest values of metrics no profile and no REST
    poller names any more (after one is changed or deleted)."""
    from netcontrol import rest_pollers

    clear_cache()
    rest_pollers.clear_cache()
    metrics = sorted(
        {
            entry.metric
            for profile in await _PROFILE_CACHE.get_or_build(_CACHE_KEY, _load_profiles)
            for entry in profile.entries
        }
        | {entry.metric for entry in await rest_pollers.all_entries()}
    )
    return await db.prune_custom_oid_values(metrics)
