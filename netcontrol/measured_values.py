"""IP SLA operation statistics and hardware sensor readings as time series.

The state checks (``routing_health`` ``ip_sla_down``, ``environment_health``
``temperature_alarm``) say whether an IP SLA probe fails or a sensor is past
a threshold the device holds. This module reads the numbers behind them, at
every poll of an SNMP-polled host, for charts and user alert rules:

* **IP SLA** (Cisco, the device types whose plan reads the IP SLA table):
  per active operation the round-trip time, jitter, loss and MOS of its
  latest operation. A UDP jitter operation gives all four (its RTT is the
  average of the packets' round trips, loss is the packets lost either way
  or missing over the packets sent, MOS only for a codec operation); any
  other operation gives its completion time as the RTT, and loss 0 when it
  completed, 100 when it timed out or failed (``routing_health.RTT_SENSES``).
  An operation not running or not yet run is left out.
* **Sensors**: temperature (celsius), voltage (volts AC or DC) and current
  (amperes) sensors with status ok, their value scaled by the sensor's
  scale and precision. Cisco: CISCO-ENTITY-SENSOR-MIB, else ENTITY-SENSOR-MIB
  (RFC 3433); every other SNMP type: ENTITY-SENSOR-MIB. A type without the
  table (Juniper, Fortinet) reads nothing.

Per item one sample per value (``ITEM_METRICS``), labels ``index`` and
``name``; per host the highest (MOS: lowest) value of each kind
(``HOST_METRICS``), unlabelled, which user alert rules and the rule Test
take. A table not read leaves its result key out (rules neither fire nor
resolve); a table walked empty is not walked again for ``EMPTY_SKIP_SECONDS``
on that host (memory per server process).

Sources, checked against the MIB texts:

  CISCO-RTTMON-MIB (ciscoRttMonMIB 1.3.6.1.4.1.9.9.42, rttMonCtrl .1.2),
  indexed by rttMonCtrlAdminIndex:
    rttMonCtrlAdminTag .1.1.3, rttMonCtrlAdminRttType .1.1.4 (echo(1),
    udpEcho(5), tcpConnect(6), http(7), dns(8), jitter(9), icmpjitter(16) ...),
    rttMonEchoAdminTargetAddress .2.1.2, rttMonEchoAdminPrecision .2.1.37
    (milliseconds(1) microseconds(2), jitter operations),
    rttMonCtrlOperState .9.1.10 (active(6)),
    rttMonLatestRttOperCompletionTime .10.1.1 (ms),
    rttMonLatestRttOperSense .10.1.2;
  rttMonLatestJitterOperTable (rttMonLatestOper .1.5, .2.1):
    NumOfRTT .1, RTTSum .2, PacketLossSD .26, PacketLossDS .27,
    PacketMIA .29, MOS .42 (x100; 0 when not computed), AvgJitter .46
  CISCO-ENTITY-SENSOR-MIB entSensorValueTable 1.3.6.1.4.1.9.9.91.1.1.1.1 and
  ENTITY-SENSOR-MIB entPhySensorTable 1.3.6.1.2.1.99.1.1.1, the same columns:
    Type .1 (voltsAC(3) voltsDC(4) amperes(5) celsius(8)), Scale .2
    (milli(8) units(9) kilo(10): 10^(3 x (scale - 9))), Precision .3,
    Value .4, Status .5 (ok(1))

Not read: the ICMP jitter table (rttMonLatestIcmpJitterOperTable; an ICMP
jitter operation gives its completion time and loss only), Juniper and
Fortinet sensor readings (no ENTITY-SENSOR-MIB).
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from netcontrol import environment_health as env, health_checks, routing_health as routing, snmp_health as sh
from netcontrol.routes.snmp import oid_sort_key, snmp_int

WalkTable = Callable[[str], Awaitable[tuple[dict, bool]]]

IP_SLA_KEY = "ip_sla_stats"
SENSOR_KEY = "sensor_values"
RESULT_KEYS = (IP_SLA_KEY, SENSOR_KEY)

# A table walked to its end empty is not walked again on that host for this
# long; ``{(host_id, source key): monotonic time}``.
EMPTY_SKIP_SECONDS = 3600.0
_SKIP_UNTIL: dict[tuple[int, str], float] = {}
# Items read per host at most (one series per value each).
MAX_OPERATIONS = 100
MAX_SENSORS = 200

# ── IP SLA: CISCO-RTTMON-MIB ────────────────────────────────────────────────

RTT_ADMIN_TYPE = "1.3.6.1.4.1.9.9.42.1.2.1.1.4"
RTT_ECHO_PRECISION = "1.3.6.1.4.1.9.9.42.1.2.2.1.37"
RTT_LATEST_COMPLETION = "1.3.6.1.4.1.9.9.42.1.2.10.1.1"
RTT_ACTIVE = 6
RTT_TYPE_JITTER = 9
RTT_PRECISION_MICROSECONDS = 2
RTT_TYPES = {
    1: "ICMP echo",
    2: "path echo",
    5: "UDP echo",
    6: "TCP connect",
    7: "HTTP",
    8: "DNS",
    9: "UDP jitter",
    11: "DHCP",
    12: "FTP",
    16: "ICMP jitter",
}
_JITTER = "1.3.6.1.4.1.9.9.42.1.5.2.1"
JITTER_NUM_RTT = f"{_JITTER}.1"
JITTER_RTT_SUM = f"{_JITTER}.2"
JITTER_LOSS_SD = f"{_JITTER}.26"
JITTER_LOSS_DS = f"{_JITTER}.27"
JITTER_MIA = f"{_JITTER}.29"
JITTER_MOS = f"{_JITTER}.42"
JITTER_AVG = f"{_JITTER}.46"
_JITTER_COLUMNS = (JITTER_NUM_RTT, JITTER_RTT_SUM, JITTER_LOSS_SD, JITTER_LOSS_DS, JITTER_MIA, JITTER_MOS, JITTER_AVG)
_OPERATION_COLUMNS = (
    routing.RTT_ADMIN_TAG,
    RTT_ADMIN_TYPE,
    routing.RTT_ECHO_TARGET,
    RTT_ECHO_PRECISION,
    routing.RTT_LATEST_SENSE,
    RTT_LATEST_COMPLETION,
)
# Completed with its round trip over the threshold: not a loss.
_SENSE_OVER_THRESHOLD = 3

# ── Sensors: CISCO-ENTITY-SENSOR-MIB / ENTITY-SENSOR-MIB ────────────────────

SENSOR_STATUS_OK = 1
# SensorDataType -> (kind, the item field holding its value).
SENSOR_TYPES: dict[int, tuple[str, str]] = {
    3: ("voltage", "voltage_v"),
    4: ("voltage", "voltage_v"),
    5: ("current", "current_a"),
    8: ("temperature", "temperature_c"),
}


@dataclass(frozen=True)
class SensorTable:
    key: str
    vendor: str
    base: str

    def column(self, number: int) -> str:
        return f"{self.base}.{number}"


CISCO_SENSORS = SensorTable("cisco_entity_sensor", "Cisco", env.ENT_SENSOR_TYPE.rsplit(".", 1)[0])
ENTITY_SENSORS = SensorTable("entity_sensor", "ENTITY-SENSOR-MIB", env.ENT_PHY_SENSOR_TYPE.rsplit(".", 1)[0])

# ── Series and rule metrics ─────────────────────────────────────────────────

# Per-item series: metric -> (result key, item field).
ITEM_METRICS: dict[str, tuple[str, str]] = {
    "ip_sla_rtt_ms": (IP_SLA_KEY, "rtt_ms"),
    "ip_sla_jitter_ms": (IP_SLA_KEY, "jitter_ms"),
    "ip_sla_loss_pct": (IP_SLA_KEY, "loss_pct"),
    "ip_sla_mos": (IP_SLA_KEY, "mos"),
    "sensor_temperature_c": (SENSOR_KEY, "temperature_c"),
    "sensor_voltage_v": (SENSOR_KEY, "voltage_v"),
    "sensor_current_a": (SENSOR_KEY, "current_a"),
}
# Whole-host rule metrics: metric -> (result key, item field, max or min).
HOST_METRICS: dict[str, tuple[str, str, Callable[..., float]]] = {
    "ip_sla_rtt_max_ms": (IP_SLA_KEY, "rtt_ms", max),
    "ip_sla_jitter_max_ms": (IP_SLA_KEY, "jitter_ms", max),
    "ip_sla_loss_max_pct": (IP_SLA_KEY, "loss_pct", max),
    "ip_sla_mos_min": (IP_SLA_KEY, "mos", min),
    "sensor_temperature_max_c": (SENSOR_KEY, "temperature_c", max),
    "sensor_voltage_min_v": (SENSOR_KEY, "voltage_v", min),
    "sensor_voltage_max_v": (SENSOR_KEY, "voltage_v", max),
    "sensor_current_max_a": (SENSOR_KEY, "current_a", max),
}
METRICS = frozenset(HOST_METRICS)
SERIES_METRICS = (*ITEM_METRICS, *HOST_METRICS)


def forget_all() -> None:
    """Drop the empty-table memory (tests)."""
    _SKIP_UNTIL.clear()


def _skipped(host_id: int, key: str) -> bool:
    return _SKIP_UNTIL.get((host_id, key), 0.0) > time.monotonic()


def _mark_empty(host_id: int, key: str) -> None:
    _SKIP_UNTIL[(host_id, key)] = time.monotonic() + EMPTY_SKIP_SECONDS


async def _walk(walk_table: WalkTable, oid: str) -> dict[str, Any] | None:
    """``{index: value}`` of one column; None when the walk was cut short."""
    rows, complete = await walk_table(oid)
    if not complete:
        return None
    return sh.rows_by_index({str(k).lstrip("."): v for k, v in rows.items()}, oid)


def _number(raw: Any) -> float | None:
    value = snmp_int(raw)
    return None if value is None else float(value)


def _round(value: float | None, places: int = 3) -> float | None:
    return None if value is None else round(value, places)


# ── IP SLA read ─────────────────────────────────────────────────────────────


def reads_ip_sla(device_type: str | None) -> bool:
    """Whether the device type's plan reads the IP SLA table."""
    return any(routing.KIND_IP_SLA in chain.kinds for chain in health_checks.plan_for_device(device_type))


def operation_stats(index: str, values: dict[str, Any]) -> dict[str, Any] | None:
    """One operation's item from its GET answers (``{column oid: value}``,
    the jitter columns included for a jitter operation); None for an
    operation not yet run."""
    sense = snmp_int(values.get(routing.RTT_LATEST_SENSE))
    if sense is None or sense == 0:
        return None
    _label, klass = routing.RTT_SENSES.get(sense, ("", sh.TRANSITIONAL))
    ok = klass == sh.OK
    failed = klass == sh.DOWN and sense != _SENSE_OVER_THRESHOLD
    rtt_type = snmp_int(values.get(RTT_ADMIN_TYPE))
    tag = sh.text(values.get(routing.RTT_ADMIN_TAG))
    item: dict[str, Any] = {
        "index": index,
        "name": f"IP SLA {index}" + (f" ({tag})" if tag else ""),
        "tag": tag,
        "type": RTT_TYPES.get(rtt_type or 0, f"type {rtt_type}" if rtt_type is not None else ""),
        "target": routing.address_text(sh.octets(values.get(routing.RTT_ECHO_TARGET))),
        "status": routing.RTT_SENSES.get(sense, (f"sense {sense}", ""))[0],
        "rtt_ms": None,
        "jitter_ms": None,
        "loss_pct": None,
        "mos": None,
    }
    if rtt_type == RTT_TYPE_JITTER:
        scale = 1000.0 if snmp_int(values.get(RTT_ECHO_PRECISION)) == RTT_PRECISION_MICROSECONDS else 1.0
        received = _number(values.get(JITTER_NUM_RTT)) or 0.0
        lost = sum(_number(values.get(oid)) or 0.0 for oid in (JITTER_LOSS_SD, JITTER_LOSS_DS, JITTER_MIA))
        rtt_sum = _number(values.get(JITTER_RTT_SUM))
        if received > 0 and rtt_sum is not None:
            item["rtt_ms"] = _round(rtt_sum / received / scale)
            jitter = _number(values.get(JITTER_AVG))
            item["jitter_ms"] = _round(jitter / scale) if jitter is not None else None
        if received + lost > 0:
            item["loss_pct"] = _round(100.0 * lost / (received + lost))
        elif failed:
            item["loss_pct"] = 100.0
        mos = _number(values.get(JITTER_MOS))
        if mos:
            item["mos"] = _round(mos / 100.0, 2)
        return item
    if ok:
        completion = _number(values.get(RTT_LATEST_COMPLETION))
        item["rtt_ms"] = completion if completion is not None else None
        item["loss_pct"] = 0.0
    elif sense == _SENSE_OVER_THRESHOLD:
        item["rtt_ms"] = _number(values.get(RTT_LATEST_COMPLETION))
        item["loss_pct"] = 0.0
    elif failed:
        item["loss_pct"] = 100.0
    return item


async def read_ip_sla(host_id: int, get: sh.Get, walk_table: WalkTable) -> dict[str, Any] | None:
    """Every active operation's latest statistics; None when not read."""
    key = routing.IP_SLA_PROBES.key
    if _skipped(host_id, key):
        return {"source": key, "items": []}
    states = await _walk(walk_table, routing.RTT_OPER_STATE)
    if states is None:
        return None
    if not states:
        _mark_empty(host_id, key)
        return {"source": key, "items": []}
    active = sorted((i for i, raw in states.items() if snmp_int(raw) == RTT_ACTIVE), key=oid_sort_key)
    truncated = max(0, len(active) - MAX_OPERATIONS)
    active = active[:MAX_OPERATIONS]
    values: dict[str, Any] = {}
    if active:
        answers = await sh.get_all(get, [f"{oid}.{i}" for i in active for oid in _OPERATION_COLUMNS])
        if answers is None:
            return None
        values.update(answers)
    jitter = [i for i in active if snmp_int(values.get(f"{RTT_ADMIN_TYPE}.{i}")) == RTT_TYPE_JITTER]
    if jitter:
        answers = await sh.get_all(get, [f"{oid}.{i}" for i in jitter for oid in _JITTER_COLUMNS])
        if answers is None:
            return None
        values.update(answers)
    items = []
    for index in active:
        item = operation_stats(index, sh.instance_values((*_OPERATION_COLUMNS, *_JITTER_COLUMNS), index, values))
        if item is not None:
            items.append(item)
    return {"source": key, "items": items, "truncated": truncated}


# ── Sensor read ─────────────────────────────────────────────────────────────


def sensor_tables(device_type: str | None) -> tuple[SensorTable, ...]:
    """The sensor tables a device type reads, tried in order."""
    key = str(device_type or "").strip().lower()
    if key in health_checks.NOT_READ:
        return ()
    if key.startswith("cisco"):
        return (CISCO_SENSORS, ENTITY_SENSORS)
    return (ENTITY_SENSORS,)


def scaled_value(raw: Any, scale: Any, precision: Any) -> float | None:
    """A sensor value in its unit: the integer times 10^(3 x (scale - 9)),
    divided by 10^precision."""
    value = snmp_int(raw)
    if value is None:
        return None
    exponent = 3 * ((snmp_int(scale) or 9) - 9) - (snmp_int(precision) or 0)
    return round(value * 10.0**exponent, 6)


async def _read_sensor_table(
    table: SensorTable, host_id: int, get: sh.Get, walk_table: WalkTable
) -> dict[str, Any] | None:
    if _skipped(host_id, table.key):
        return {"source": table.key, "items": []}
    types = await _walk(walk_table, table.column(1))
    if types is None:
        return None
    if not types:
        _mark_empty(host_id, table.key)
        return {"source": table.key, "items": []}
    wanted = sorted((i for i, raw in types.items() if snmp_int(raw) in SENSOR_TYPES), key=oid_sort_key)
    truncated = max(0, len(wanted) - MAX_SENSORS)
    wanted = wanted[:MAX_SENSORS]
    columns = (table.column(2), table.column(3), table.column(4), table.column(5))
    names = (sh.ENT_PHYSICAL_NAME, sh.ENT_PHYSICAL_DESCR)
    values: dict[str, Any] = {}
    if wanted:
        answers = await sh.get_all(get, [f"{oid}.{i}" for i in wanted for oid in (*columns, *names)])
        if answers is None:
            return None
        values.update(answers)
    items = []
    for index in wanted:
        row = sh.instance_values((*columns, *names), index, values)
        if snmp_int(row[table.column(5)]) != SENSOR_STATUS_OK:
            continue
        value = scaled_value(row[table.column(4)], row[table.column(2)], row[table.column(3)])
        if value is None:
            continue
        kind, field = SENSOR_TYPES[snmp_int(types[index]) or 0]
        items.append({"index": index, "name": sh.entity_name(row) or f"sensor {index}", "kind": kind, field: value})
    return {"source": table.key, "items": items, "truncated": truncated}


async def read_sensors(host_id: int, device_type: str | None, get: sh.Get, walk_table: WalkTable) -> dict | None:
    """The first sensor table of the device type with readings; None when
    a table was not read."""
    last: dict[str, Any] | None = None
    for table in sensor_tables(device_type):
        read = await _read_sensor_table(table, host_id, get, walk_table)
        if read is None:
            return None
        if read["items"]:
            return read
        last = read
    return last


async def read_in_poll(host_id: int, device_type: str | None, get: sh.Get, walk_table: WalkTable) -> dict[str, Any]:
    """The poll result entries: ``{IP_SLA_KEY: ..., SENSOR_KEY: ...}``,
    each left out when its table was not read."""
    out: dict[str, Any] = {}
    if reads_ip_sla(device_type):
        ip_sla = await read_ip_sla(host_id, get, walk_table)
        if ip_sla is not None:
            out[IP_SLA_KEY] = ip_sla
    sensors = await read_sensors(host_id, device_type, get, walk_table)
    if sensors is not None:
        out[SENSOR_KEY] = sensors
    return out


# ── Metrics ─────────────────────────────────────────────────────────────────


def series_labels(item: dict[str, Any]) -> str:
    """The labels of an item's samples (one series per operation or sensor)."""
    return json.dumps({"index": str(item["index"]), "name": str(item.get("name") or "")}, sort_keys=True)


def _values(res: dict, key: str, field: str) -> list[float]:
    read = res.get(key)
    if not isinstance(read, dict):
        return []
    return [float(item[field]) for item in read.get("items") or [] if item.get(field) is not None]


def metric_value(res: dict, metric: str) -> float | None:
    """A whole-host rule metric; None when the poll read no value for it."""
    spec = HOST_METRICS.get(metric)
    if spec is None:
        return None
    key, field, pick = spec
    values = _values(res, key, field)
    return pick(values) if values else None


def metric_sample_rows(res: dict) -> list[tuple]:
    """``(host_id, metric, labels, value)``: each item's values and the
    whole-host metrics."""
    host_id = res["host_id"]
    rows: list[tuple] = []
    for metric, (key, field) in ITEM_METRICS.items():
        read = res.get(key)
        if not isinstance(read, dict):
            continue
        for item in read.get("items") or []:
            if item.get(field) is not None:
                rows.append((host_id, metric, series_labels(item), float(item[field])))
    for metric in HOST_METRICS:
        value = metric_value(res, metric)
        if value is not None:
            rows.append((host_id, metric, "{}", value))
    return rows
