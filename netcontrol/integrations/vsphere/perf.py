"""Disk latency and network traffic of vSphere hosts and virtual machines.

The inventory read (``collector.collect_vsphere``) gives CPU, memory and
storage; these two come from the performance manager and are read after it,
on the same session, for every host that is connected and powered on and
every virtual machine that is running:

1. the list of counters (``perfCounter`` of the performance manager) is read
   once and the three wanted ones are found in it by group, name, rollup,
   kind and unit (:data:`WANTED`). A counter's number differs from server to
   server and is never assumed;
2. ``QueryPerfProviderSummary`` of the first host and of the first machine
   says whether the server keeps current values and how often it refreshes
   them (all hosts, and all machines, of one server share that);
3. ``QueryPerf`` asks for the newest value of each counter, summed over the
   object (instance ``""``), several objects a request
   (:data:`SERIES_PER_REQUEST` series). A request the server refuses is
   halved until one object is left; that object is then not read. A pass
   that is refused :data:`GIVE_UP_AFTER` objects and reads none stops.

``collect_performance`` puts ``disk_latency_ms`` (the highest latency of the
object's disks, in milliseconds), ``net_in_bps`` and ``net_out_bps`` (bits
per second received and sent) on each host and machine record. A value that
was not read is ``None``, never 0: a server without a performance manager, a
counter it does not have, an object it refused, a negative or stale reading.
It never raises: the inventory is already read, and what could not be read
here is reported under ``raw["performance"]``.

A value is one reading of the server (a 20-second average on current
releases), not an average over the time between two collections.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, NamedTuple

from netcontrol.integrations.vsphere.client import Ref, VsphereApiError, VsphereClient, as_list

LOGGER = logging.getLogger(__name__)

# The client's budget of value series in one ``QueryPerf``.
SERIES_PER_REQUEST = 32
# The most hosts and machines one pass asks about (hosts first); the rest
# are reported as not read.
MAX_ENTITIES = 2000
# A reading this much older than the newest one of the pass is stale.
MAX_SAMPLE_AGE_SECONDS = 1800
# A pass that was refused this many objects and read none gives up: the
# account may not read these values, and asking on would only load the server.
GIVE_UP_AFTER = 10
# How many times one pass logs in again after its session expired.
MAX_RELOGINS = 2
_MAX_ERROR_CHARS = 300
_CONNECTED = "connected"
_POWERED_ON = "poweredOn"
# The vendor's kilobyte is 1024 bytes.
_BITS_PER_KILOBYTE = 8 * 1024

RESULT_KEY = "performance"
VALUE_KEYS = ("disk_latency_ms", "net_in_bps", "net_out_bps")


class Counter(NamedTuple):
    """One wanted counter, as the server's list describes it."""

    value_key: str
    group: str
    name: str
    rollup: str
    stats: str
    unit: str
    # What a reading is multiplied by to give the stored unit.
    factor: float = 1.0


WANTED: tuple[Counter, ...] = (
    Counter("disk_latency_ms", "disk", "maxTotalLatency", "latest", "absolute", "millisecond"),
    Counter("net_in_bps", "net", "received", "average", "rate", "kiloBytesPerSecond", _BITS_PER_KILOBYTE),
    Counter("net_out_bps", "net", "transmitted", "average", "rate", "kiloBytesPerSecond", _BITS_PER_KILOBYTE),
)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _number(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = _text(value)
    if text.lstrip("-").isdigit():
        return int(text)
    return None


def _element_key(info: Any) -> str:
    return _text(info.get("key")) if isinstance(info, dict) else ""


def resolve_counters(infos: Any) -> dict[int, Counter]:
    """The server's number of each wanted counter it has, from its list of
    counters. One the list does not describe exactly is left out."""
    found: dict[int, Counter] = {}
    seen: set[str] = set()
    for info in as_list(infos):
        if not isinstance(info, dict):
            continue
        number = _number(info.get("key"))
        if number is None:
            continue
        described = (
            _element_key(info.get("groupInfo")),
            _element_key(info.get("nameInfo")),
            _text(info.get("rollupType")),
            _text(info.get("statsType")),
            _element_key(info.get("unitInfo")),
        )
        for counter in WANTED:
            if counter.value_key not in seen and described == counter[1:6]:
                found[number] = counter
                seen.add(counter.value_key)
    return found


def targets(raw: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The references of the hosts and of the machines whose values can be
    read now: a host that is connected and powered on, a machine that is
    running on a host vCenter still talks to."""

    def running(rows: Any) -> list[str]:
        return [
            str(row["ref"])
            for row in rows or []
            if isinstance(row, dict)
            and ":" in str(row.get("ref") or "")
            and row.get("connection_state") == _CONNECTED
            and row.get("power_state") == _POWERED_ON
        ]

    return running(raw.get("hosts")), running(raw.get("virtual_machines"))


def _ref(key: str) -> Ref:
    kind, _, value = key.partition(":")
    return Ref(kind, value)


def _time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(_text(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_answer(answers: list[Any], counters: dict[int, Counter]) -> dict[str, dict[str, Any]]:
    """``{reference: {value_key: reading, "at": time}}`` of one ``QueryPerf``
    answer: the newest reading of each wanted counter summed over the
    object. A series whose values do not line up with the sample times, a
    reading below zero (the server's "no value") and a series of one
    instance only are left out."""
    out: dict[str, dict[str, Any]] = {}
    for answer in answers:
        if not isinstance(answer, dict) or not isinstance(answer.get("entity"), Ref):
            continue
        samples = [s for s in as_list(answer.get("sampleInfo")) if isinstance(s, dict)]
        if not samples:
            continue
        at = _time(samples[-1].get("timestamp"))
        if at is None or at.tzinfo is None:
            continue
        values: dict[str, Any] = {}
        for series in as_list(answer.get("value")):
            if not isinstance(series, dict) or not isinstance(series.get("id"), dict):
                continue
            counter = counters.get(_number(series["id"].get("counterId")) or -1)
            if counter is None or _text(series["id"].get("instance")):
                continue
            readings = as_list(series.get("value"))
            if len(readings) != len(samples):
                continue
            reading = _number(readings[-1])
            if reading is None or reading < 0:
                continue
            values[counter.value_key] = float(reading) * counter.factor
        if values:
            out[answer["entity"].key] = {**values, "at": at}
    return out


def drop_stale(found: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Without the readings much older than the newest one of the pass: an
    object whose values stopped being refreshed has no current value."""
    times = [entry["at"] for entry in found.values()]
    if not times:
        return found
    newest = max(times)
    return {
        key: entry for key, entry in found.items() if (newest - entry["at"]).total_seconds() <= MAX_SAMPLE_AGE_SECONDS
    }


def apply_values(raw: dict[str, Any], found: dict[str, dict[str, Any]]) -> None:
    """Put the readings on the host and machine records; every record gets
    the three keys, ``None`` where nothing was read."""
    for key in ("hosts", "virtual_machines"):
        for row in raw.get(key) or []:
            if not isinstance(row, dict):
                continue
            values = found.get(str(row.get("ref") or "")) or {}
            for value_key in VALUE_KEYS:
                row[value_key] = values.get(value_key)


def _error(exc: VsphereApiError) -> str:
    text = str(exc)
    if exc.detail and exc.detail not in text:
        text = f"{text}: {exc.detail}"
    return text[:_MAX_ERROR_CHARS]


class _Reader:
    """One pass over the performance manager."""

    def __init__(self, client: VsphereClient, manager: Ref) -> None:
        self.client = client
        self.manager = manager
        self.relogins = 0
        self.refused: list[str] = []

    async def _again(self, exc: VsphereApiError) -> bool:
        """Whether the call may be sent again: the session expired and the
        pass logged in again."""
        if not exc.not_authenticated or self.relogins >= MAX_RELOGINS:
            return False
        self.relogins += 1
        await self.client.login()
        return True

    async def counters(self) -> dict[int, Counter]:
        arguments = {
            "specSet": {
                "propSet": {"type": self.manager.type, "all": False, "pathSet": ["perfCounter"]},
                "objectSet": {"obj": self.manager, "skip": False},
            },
            "options": {"maxObjects": 1},
        }
        collector = self.client.content["propertyCollector"]
        try:
            result = await self.client.call("RetrievePropertiesEx", collector, arguments)
        except VsphereApiError as exc:
            if not await self._again(exc):
                raise
            result = await self.client.call("RetrievePropertiesEx", collector, arguments)
        for item in as_list(result.get("objects")) if isinstance(result, dict) else []:
            for entry in as_list(item.get("propSet")) if isinstance(item, dict) else []:
                if isinstance(entry, dict) and entry.get("name") == "perfCounter":
                    return resolve_counters(entry.get("val"))
        return {}

    async def interval(self, ref: str) -> int | None:
        """How often the server refreshes the current values of objects like
        ``ref``, in seconds; ``None`` when it keeps none."""
        try:
            summary = await self.client.call("QueryPerfProviderSummary", self.manager, {"entity": _ref(ref)})
        except VsphereApiError as exc:
            if not await self._again(exc):
                raise
            summary = await self.client.call("QueryPerfProviderSummary", self.manager, {"entity": _ref(ref)})
        if not isinstance(summary, dict) or str(summary.get("currentSupported")).strip().lower() != "true":
            return None
        rate = _number(summary.get("refreshRate"))
        return rate if rate is not None and rate > 0 else None

    async def read(self, refs: list[str], interval: int, counters: dict[int, Counter]) -> dict[str, dict[str, Any]]:
        """The newest readings of ``refs``. A refused request is halved; one
        object the server refuses is listed under ``refused``. An error that
        ends the pass (the server is gone) raises."""
        if not refs:
            return {}
        spec = [
            {
                "entity": _ref(ref),
                "maxSample": 1,
                "metricId": [{"counterId": number, "instance": ""} for number in sorted(counters)],
                "intervalId": interval,
            }
            for ref in refs
        ]
        try:
            try:
                answers = await self.client.call_all("QueryPerf", self.manager, {"querySpec": spec})
            except VsphereApiError as exc:
                if not await self._again(exc):
                    raise
                answers = await self.client.call_all("QueryPerf", self.manager, {"querySpec": spec})
        except VsphereApiError as exc:
            if exc.stop or exc.not_authenticated:
                raise
            if len(refs) == 1:
                self.refused.append(refs[0])
                return {}
            half = len(refs) // 2
            found = await self.read(refs[:half], interval, counters)
            found.update(await self.read(refs[half:], interval, counters))
            return found
        return parse_answer(answers, counters)


async def collect_performance(client: VsphereClient, raw: dict[str, Any]) -> dict[str, Any]:
    """Read disk latency and network traffic into ``raw`` (the result of
    ``collect_vsphere`` on the same, still open ``client``) and return what
    is also stored as ``raw["performance"]``:

    ``available``  the server has a performance manager with the counters
    ``complete``   every object asked about answered
    ``asked`` / ``read``  how many objects were asked about / gave a value
    ``not_read``   the references that gave none (refused, or over the cap)
    ``error``      why the pass stopped early, ``""`` when it did not

    Never raises."""
    status: dict[str, Any] = {
        "available": False,
        "complete": False,
        "asked": 0,
        "read": 0,
        "not_read": [],
        "error": "",
    }
    found: dict[str, dict[str, Any]] = {}
    reader: _Reader | None = None
    try:
        hosts, machines = targets(raw)
        manager = client.content.get("perfManager") if client.content else None
        if isinstance(manager, Ref):
            reader = _Reader(client, manager)
            counters = await reader.counters()
            status["available"] = bool(counters)
            if counters:
                per_request = max(1, SERIES_PER_REQUEST // len(counters))
                room = MAX_ENTITIES
                for refs in (hosts, machines):
                    wanted, over = refs[:room], refs[room:]
                    room -= len(wanted)
                    status["not_read"].extend(over)
                    status["asked"] += len(wanted)
                    interval = await reader.interval(wanted[0]) if wanted else None
                    if interval is None:
                        # The server keeps no current values of these objects.
                        status["not_read"].extend(wanted)
                        continue
                    for start in range(0, len(wanted), per_request):
                        found.update(await reader.read(wanted[start : start + per_request], interval, counters))
                        if not found and len(reader.refused) >= GIVE_UP_AFTER:
                            status["not_read"].extend(wanted[start + per_request :])
                            raise VsphereApiError("The vSphere server refused every disk and network value asked for")
    except VsphereApiError as exc:
        status["error"] = _error(exc)
    except Exception:  # Keep the inventory and any batches already read.
        LOGGER.warning("Unexpected error reading vSphere performance values", exc_info=True)
        status["error"] = "Plexus could not finish reading disk latency and network traffic."
    if reader is not None:
        status["not_read"].extend(reader.refused)
    found = drop_stale(found)
    apply_values(raw, found)
    status["read"] = len(found)
    status["complete"] = bool(status["available"]) and not status["error"] and status["read"] >= status["asked"]
    raw[RESULT_KEY] = status
    return status
