"""Custom OID profiles: extra SNMP objects the monitoring poll reads.

A profile (``custom_oid_profiles``, **Monitoring > Configure > OID
Profiles**) names up to ``MAX_ENTRIES_PER_PROFILE`` SNMP instances, each::

    {"oid": "1.3.6.1.2.1.6.9.0", "metric_name": "tcp_current_estab",
     "label": "TCP connections", "type": "gauge"}

Which profiles apply to a host (``profile_applies``):

- a profile with a **device type** applies to every host whose device type
  contains it (case-insensitive), as the built-in vendor OIDs match;
- else a profile with a **vendor** applies to every host whose vendor OID
  set (the built-in map, or an admin's vendor OID override) has that vendor
  (case-insensitive: ``Cisco``, ``Juniper``, ``Generic``...);
- else the profile applies to every host polled over SNMP.

The poll GETs (never walks) the instances of the profiles that apply, in
requests of ``snmp_health.OIDS_PER_GET``, in the SNMP session it already
has, and at most ``MAX_OIDS_PER_HOST`` per host (profiles in id order; a
metric name a profile earlier in that order already took is skipped).
Each numeric answer is the metric ``custom_<metric_name>``: a ``gauge``
stores the value read, a ``counter`` the change per second since the
previous poll of the host (from the second poll on, and again from the
second poll after Plexus starts or the counter resets). An instance the
device does not have, or a value that is not a number, is skipped; a
request the device does not answer ends the custom read of that poll. None
of it ever fails the poll.

A stored profile that does not validate (``parse_entries``) is skipped by
the poll; the API refuses to save one. The profiles are cached for
``_CACHE_TTL`` seconds, and the cache is cleared whenever one is created,
changed or deleted, so a poll costs no query per host for them.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import routes.database as db

from netcontrol import snmp_health
from netcontrol.bounded_map import BoundedDict
from netcontrol.integrations.link_metrics import number
from netcontrol.payload_cache import PayloadCache
from netcontrol.routes.metrics_engine import CUSTOM_METRIC_PREFIX, _counter_delta
from netcontrol.routes.snmp import _snmp_str, snmp_int
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.custom_oids")

TYPES = ("gauge", "counter")
MAX_ENTRIES_PER_PROFILE = 50
MAX_OIDS_PER_HOST = 100
MAX_LABEL_LENGTH = 100
MAX_OID_LENGTH = 256
# Lower-case letters, digits and underscores, starting with a letter.
METRIC_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
# Dotted numeric, at least two arcs (a leading dot is accepted and dropped).
_OID_RE = re.compile(r"^[0-2](?:\.\d{1,10}){1,127}$")


@dataclass(frozen=True)
class OidEntry:
    oid: str
    metric_name: str
    label: str
    type: str

    @property
    def metric(self) -> str:
        """The stored metric (and alert rule metric) name."""
        return CUSTOM_METRIC_PREFIX + self.metric_name


@dataclass(frozen=True)
class Profile:
    id: int
    vendor: str
    device_type: str
    entries: tuple[OidEntry, ...]


# Every valid stored profile, under one key, built by one query.
_CACHE_TTL = 300.0  # seconds
_CACHE_KEY = "all"
_PROFILE_CACHE: PayloadCache[tuple[Profile, ...]] = PayloadCache("custom-oid-profiles", ttl=_CACHE_TTL, max_entries=1)

# (host_id, metric, oid) -> (counter value, monotonic time it was read): the
# previous reading of each counter, for the per-second rate. In memory: the
# first poll after a restart only records the reading.
_COUNTERS: BoundedDict = BoundedDict(200_000)


def is_custom_metric(metric: str) -> bool:
    """Whether ``metric`` is a well-formed custom metric name
    (``custom_<metric_name>``)."""
    return metric.startswith(CUSTOM_METRIC_PREFIX) and bool(METRIC_NAME_RE.match(metric[len(CUSTOM_METRIC_PREFIX) :]))


def parse_entries(raw: Any) -> list[OidEntry]:
    """The entries of an ``oids_json`` (a JSON text or an already parsed
    list); ``ValueError`` with the reason when it is not valid."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raise ValueError("OID mappings must be valid JSON") from None
    if not isinstance(raw, list):
        raise ValueError("OID mappings must be a JSON list")
    if len(raw) > MAX_ENTRIES_PER_PROFILE:
        raise ValueError(f"A profile holds at most {MAX_ENTRIES_PER_PROFILE} OID mappings")
    entries: list[OidEntry] = []
    seen: set[str] = set()
    for n, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"OID mapping {n} must be an object")
        oid = str(item.get("oid") or "").strip().removeprefix(".")
        if len(oid) > MAX_OID_LENGTH or not _OID_RE.match(oid):
            raise ValueError(f"OID mapping {n}: oid must be a dotted numeric OID such as 1.3.6.1.2.1.1.3.0")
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
        entries.append(OidEntry(oid=oid, metric_name=metric_name, label=label.strip(), type=kind))
    return entries


def entries_json(entries: Iterable[OidEntry]) -> str:
    """Validated entries as the ``oids_json`` that is stored."""
    return json.dumps(
        [{"oid": e.oid, "metric_name": e.metric_name, "label": e.label, "type": e.type} for e in entries],
        indent=2,
    )


def profile_applies(profile: Profile, device_type: str, vendor: str) -> bool:
    """Whether ``profile`` applies to a host of ``device_type`` whose vendor
    OID set has ``vendor`` (see the module docstring)."""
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
                )
            )
    return tuple(profiles)


async def entries_for_host(device_type: str, vendor: str) -> list[OidEntry]:
    """The entries the poll reads from a host: those of the profiles that
    apply, one per metric name, at most ``MAX_OIDS_PER_HOST``."""
    profiles = await _PROFILE_CACHE.get_or_build(_CACHE_KEY, _load_profiles)
    chosen: list[OidEntry] = []
    taken: set[str] = set()
    for profile in profiles:
        if not profile_applies(profile, device_type, vendor):
            continue
        for entry in profile.entries:
            if entry.metric_name in taken:
                continue
            if len(chosen) >= MAX_OIDS_PER_HOST:
                return chosen
            taken.add(entry.metric_name)
            chosen.append(entry)
    return chosen


def values_from_answers(
    host_id: int, entries: Iterable[OidEntry], answers: Mapping[str, Any], now: float
) -> dict[str, float]:
    """``{metric: value}`` of the answers to one read (``answers`` keyed by
    OID without a leading dot): a gauge's number, a counter's change per
    second since its previous reading (none at the first reading or after
    a reset)."""
    values: dict[str, float] = {}
    for entry in entries:
        raw = answers.get(entry.oid)
        if entry.type == "gauge":
            value = number(_snmp_str(raw)) if raw is not None else None
            if value is not None:
                values[entry.metric] = value
            continue
        key = (host_id, entry.metric, entry.oid)
        count = snmp_int(raw)
        if count is None or count < 0:
            _COUNTERS.pop(key, None)
            continue
        previous = _COUNTERS.get(key)
        _COUNTERS[key] = (count, now)
        if previous is None:
            continue
        elapsed = now - previous[1]
        delta = _counter_delta(previous[0], count)
        if elapsed > 0 and delta is not None:
            values[entry.metric] = delta / elapsed
    return values


async def read_for_host(host_id: int, device_type: str, vendor: str, get: snmp_health.Get) -> dict[str, float]:
    """GET the custom OIDs that apply to a host with the poll's ``get`` and
    return ``{metric: value}``; ``{}`` when none apply or none answered.
    Never raises."""
    try:
        entries = await entries_for_host(device_type, vendor)
        if not entries:
            return {}
        answers = await snmp_health.get_all(get, [entry.oid for entry in entries])
        if answers is None:
            return {}
        return values_from_answers(host_id, entries, answers, time.monotonic())
    except Exception as exc:
        LOGGER.warning("custom OIDs: read of host %s failed: %s", host_id, redact_value(str(exc)))
        return {}
