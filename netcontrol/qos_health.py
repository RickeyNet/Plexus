"""QoS policy monitoring: per-class statistics of Cisco class-based QoS read
by the monitoring poll over SNMP, drop alerts and per-class time series.

**What is read.** CISCO-CLASS-BASED-QOS-MIB on Cisco IOS and IOS XE
(``QOS_DEVICE_TYPES``). Each service policy attached to an interface (one
row of ``cbQosServicePolicyTable``: its interface and direction) holds a
tree of runtime objects (``cbQosObjectsTable``): the policy map, its class
maps, and each class map's actions (queueing, police, ...); a nested child
policy map hangs under a class of its parent. The read joins them into one
row per class: interface, direction, policy map, class map, the parent
policy and class of a nested policy, whether the class has a priority
(low latency) queue, and from the counters since the previous read: the
offered (pre-policy) and transmitted (post-policy) rates, the drop rate in
bits and packets per second, the drop percentage of the offered bytes,
no-buffer drops, the current queue depth and queue discards, and for a
policed class its conformed / exceeded / violated rates.

**Cost.** The configuration (directions, the object tree, the policy and
class names, which queueing actions are priority) is read once and kept in
the server process (``_CONFIGS``): read again after ``CONFIG_TTL_SECONDS``
(an hour), when the set of service policies (the one column walked every
read, ``cbQosIfIndex``) changes, or when the walked counters show a class
the cache does not know. Each read then walks only the
counter columns used: five of ``cbQosCMStatsTable``, two of
``cbQosQueueingStatsTable`` when a class queues, three of
``cbQosPoliceStatsTable`` when a class polices. A host with more classes
than ``qos_max_classes`` reads the first ones (by interface, direction,
policy and object index) with GETs of just their counters, and its detail
says how many were left out (``truncated``). The whole read runs at most
every ``qos_poll_interval_seconds`` (default 300) per host, not at every
poll, and not at all with ``qos_monitoring_enabled`` off. The empty-table
rules are ``health_checks``'s: a host with no service policy is asked one
walk an hour after its third empty read.

**Alerts** (``qos_class_drops``, one per host, interface, direction and
class, key ``<host id>:qos_class_drops:<interface>:<direction>:<class
path>``): a class whose drops held at ``qos_drop_consecutive`` reads in a
row (default 2). A priority class (a ``priority`` queueing action, or a
name matching ``qos_priority_classes``, globs such as ``*voice*``) alerts
on any drop, critical; another class when its drops reach
``qos_drop_pct_threshold`` % of the offered bytes and
``qos_drop_min_bps``, warning. ``class-default`` drops under congestion
are normal and never alert unless ``qos_alert_class_default`` is on. An
alert resolves at the first read where the class does not drop, or is no
longer in the policies; a read with no rate for the class (the first read,
a counter reset), or one where it still drops past its threshold while its
streak builds again, keeps it. The streaks and the counters of the last
read are saved with the other health memory (``netcontrol.health_memory``,
``MEMORY``), so a restart neither loses a read's rates nor clears an open
alert and raises it again; a saved read older than a few poll intervals is
not put back (no rate, rather than one over the whole downtime).

**Rule metrics** (whole host, for user alert rules): ``qos_drop_pct_max``,
the highest drop % of any class but ``class-default``, and
``qos_priority_drop_bps``, the drops of the priority classes. The
per-interface rule model (one value per interface) does not fit a value
per class, so per-class thresholds are the built-in alert's settings.

**Samples** (``metric_sample_rows``): per class ``CLASS_METRICS`` with the
labels ``if_name``, ``direction``, ``policy``, ``class`` and ``parent``
(``<parent policy>/<parent class>`` of a nested policy, else ""), and the
two rule metrics; rolled up hourly and daily like every metric sample.

Sources, checked against the MIB text (CISCO-CLASS-BASED-QOS-MIB,
ciscoCBQosMIB 1.3.6.1.4.1.9.9.166, ciscoCBQosMIBObjects .1):

  cbQosServicePolicyTable .1.1.1.1, INDEX cbQosPolicyIndex:
    cbQosIfType           .2  mainInterface(1) subInterface(2) frDLCI(3)
                              atmPVC(4) controlPlane(5) vlanPort(6) evc(7)
                              tunnel(8) wirelessInterface(9)
    cbQosPolicyDirection  .3  input(1) output(2)
    cbQosIfIndex          .4
  cbQosObjectsTable .1.5.1.1, INDEX cbQosPolicyIndex, cbQosObjectsIndex:
    cbQosConfigIndex        .2
    cbQosObjectsType        .3  policymap(1) classmap(2) matchStatement(3)
                                queueing(4) randomDetect(5)
                                trafficShaping(6) police(7) set(8) ...
    cbQosParentObjectsIndex .4  a class map: its policy map; an action: its
                                class map; a top policy map: 0; a nested
                                policy map: the class map it is attached to
  cbQosPolicyMapCfgTable .1.6.1.1, INDEX cbQosConfigIndex: cbQosPolicyMapName .1
  cbQosCMCfgTable .1.7.1.1, INDEX cbQosConfigIndex: cbQosCMName .1
  cbQosQueueingCfgTable .1.9.1.1, INDEX cbQosConfigIndex:
    cbQosQueueingCfgPriorityEnabled .4 TruthValue
  cbQosCMStatsTable .1.15.1.1, INDEX cbQosPolicyIndex, cbQosObjectsIndex
  (of the class map):
    cbQosCMPrePolicyByte64 .6, cbQosCMPostPolicyByte64 .10,
    cbQosCMDropPkt64 .14, cbQosCMDropByte64 .17, cbQosCMNoBufDropPkt64 .21
  cbQosPoliceStatsTable .1.17.1.1 (of the police action):
    cbQosPoliceConformedByte64 .6, ExceededByte64 .13, ViolatedByte64 .20
  cbQosQueueingStatsTable .1.18.1.1 (of the queueing action):
    cbQosQueueingCurrentQDepth .1 (Gauge32, octets), DiscardPkt64 .8

Control plane policies (CoPP) are not read: their drops are policing by
design. NX-OS, IOS XR and ASA are not asked (their support of these tables
was not confirmed). Not checked against a live device.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol import health_checks, health_memory, poll_schedule, snmp_health as sh
from netcontrol.interface_rules import format_value, parse_rule_alert_key
from netcontrol.ipsec_health import _rate as counter_rate
from netcontrol.routes.snmp import oid_sort_key, snmp_int

LOGGER = logging.getLogger("plexus.qos_health")

# Where the read's state sits in the poll result.
RESULT_KEY = "qos_health"
SOURCE_KEY = "cisco_cbqos"
VENDOR = "Cisco"
QOS_DEVICE_TYPES = frozenset({"cisco_ios", "cisco_xe"})

ALERT_METRIC = "qos_class_drops"
ALERT_TYPE = "threshold"
# Whole-host rule metrics.
DROP_PCT_MAX_METRIC = "qos_drop_pct_max"
PRIORITY_DROP_METRIC = "qos_priority_drop_bps"
METRICS = frozenset({DROP_PCT_MAX_METRIC, PRIORITY_DROP_METRIC})
# Per-class samples (labels if_name, direction, policy, class, parent) and
# the class row field each is taken from.
CLASS_METRIC_FIELDS: dict[str, str] = {
    "qos_class_offered_bps": "offered_bps",
    "qos_class_post_bps": "post_bps",
    "qos_class_drop_bps": "drop_bps",
    "qos_class_drop_pct": "drop_pct",
    "qos_class_queue_depth_bytes": "queue_depth_bytes",
}
CLASS_METRICS = tuple(CLASS_METRIC_FIELDS)

MIB = "1.3.6.1.4.1.9.9.166.1"
_SP = f"{MIB}.1.1.1"
SP_IF_TYPE = f"{_SP}.2"
SP_DIRECTION = f"{_SP}.3"
SP_IF_INDEX = f"{_SP}.4"
_OBJ = f"{MIB}.5.1.1"
OBJ_CONFIG_INDEX = f"{_OBJ}.2"
OBJ_TYPE = f"{_OBJ}.3"
OBJ_PARENT = f"{_OBJ}.4"
POLICY_MAP_NAME = f"{MIB}.6.1.1.1"
CLASS_MAP_NAME = f"{MIB}.7.1.1.1"
QUEUEING_PRIORITY_ENABLED = f"{MIB}.9.1.1.4"
_CM = f"{MIB}.15.1.1"
CM_PRE_POLICY_BYTE64 = f"{_CM}.6"
CM_POST_POLICY_BYTE64 = f"{_CM}.10"
CM_DROP_PKT64 = f"{_CM}.14"
CM_DROP_BYTE64 = f"{_CM}.17"
CM_NO_BUF_DROP_PKT64 = f"{_CM}.21"
_POL = f"{MIB}.17.1.1"
POLICE_CONFORMED_BYTE64 = f"{_POL}.6"
POLICE_EXCEEDED_BYTE64 = f"{_POL}.13"
POLICE_VIOLATED_BYTE64 = f"{_POL}.20"
_Q = f"{MIB}.18.1.1"
QUEUE_CURRENT_DEPTH = f"{_Q}.1"
QUEUE_DISCARD_PKT64 = f"{_Q}.8"

CM_COLUMNS = (CM_PRE_POLICY_BYTE64, CM_POST_POLICY_BYTE64, CM_DROP_BYTE64, CM_DROP_PKT64, CM_NO_BUF_DROP_PKT64)
QUEUE_COLUMNS = (QUEUE_CURRENT_DEPTH, QUEUE_DISCARD_PKT64)
POLICE_COLUMNS = (POLICE_CONFORMED_BYTE64, POLICE_EXCEEDED_BYTE64, POLICE_VIOLATED_BYTE64)
CONFIG_COLUMNS = (
    SP_IF_TYPE,
    SP_DIRECTION,
    OBJ_CONFIG_INDEX,
    OBJ_TYPE,
    OBJ_PARENT,
    POLICY_MAP_NAME,
    CLASS_MAP_NAME,
    QUEUEING_PRIORITY_ENABLED,
)

OBJ_POLICYMAP = 1
OBJ_CLASSMAP = 2
OBJ_QUEUEING = 4
OBJ_POLICE = 7
IF_TYPE_MAIN = 1
IF_TYPE_SUB = 2
IF_TYPE_CONTROL_PLANE = 5
IF_TYPES = {
    1: "main interface",
    2: "subinterface",
    3: "Frame Relay DLCI",
    4: "ATM PVC",
    5: "control plane",
    6: "VLAN port",
    7: "EVC",
    8: "tunnel",
    9: "wireless interface",
}
DIRECTIONS = {1: "input", 2: "output"}
TRUTH_TRUE = 1
CLASS_DEFAULT = "class-default"

# How long the configuration of a host is kept before it is read again.
CONFIG_TTL_SECONDS = 3600.0
# The row cap of the configuration walks (the object table lists every
# class, match statement and action of every service policy).
CONFIG_WALK_MAX_ROWS = 20000

# The priority class globs (``qos_priority_classes``): their text at most,
# and how many. ``netcontrol.routes.state`` holds the settings, their
# defaults, and sanitizes them.
MAX_PATTERN_TEXT = 512
MAX_PATTERNS = 32

_NEVER = float("-inf")


# ── Settings ────────────────────────────────────────────────────────────────


def parse_patterns(text: Any) -> tuple[str, ...]:
    """The globs of ``qos_priority_classes``: comma-separated, trimmed,
    lower case, empty ones and repeats dropped, at most ``MAX_PATTERNS``."""
    parts = [p.strip().lower() for p in str(text or "").split(",")]
    return tuple(dict.fromkeys(p for p in parts if p))[:MAX_PATTERNS]


@dataclass(frozen=True)
class Settings:
    enabled: bool = True
    interval_seconds: float = 300.0
    max_classes: int = 200
    drop_pct: float = 1.0
    min_bps: float = 8000.0
    consecutive: int = 2
    priority_patterns: tuple[str, ...] = parse_patterns(state.MONITORING_DEFAULTS["qos_priority_classes"])
    alert_class_default: bool = False


def settings() -> Settings:
    cfg = state.MONITORING_CONFIG
    defaults = state.MONITORING_DEFAULTS

    def value(key: str) -> Any:
        return cfg.get(key, defaults.get(key))

    return Settings(
        enabled=bool(value("qos_monitoring_enabled")),
        interval_seconds=float(value("qos_poll_interval_seconds") or 300),
        max_classes=int(value("qos_max_classes") or 200),
        drop_pct=float(value("qos_drop_pct_threshold") or 0.0),
        min_bps=float(value("qos_drop_min_bps") or 0.0),
        consecutive=max(1, int(value("qos_drop_consecutive") or 1)),
        priority_patterns=parse_patterns(value("qos_priority_classes")),
        alert_class_default=bool(value("qos_alert_class_default")),
    )


def is_default_class(name: str) -> bool:
    return name.strip().lower() == CLASS_DEFAULT


def priority_by_name(name: str, patterns: Iterable[str]) -> bool:
    """Whether a class name matches one of the priority globs (ignoring
    case); ``class-default`` never does."""
    lowered = name.strip().lower()
    if is_default_class(lowered):
        return False
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in patterns)


# ── The configuration ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class QosClass:
    """One class map instance of a service policy."""

    policy_index: str
    object_index: str
    if_index: int
    if_type: int
    direction: str
    policy: str
    name: str
    parent_policy: str = ""
    parent_class: str = ""
    priority_queue: bool = False
    queue_object: str = ""
    police_object: str = ""

    @property
    def instance(self) -> str:
        return f"{self.policy_index}.{self.object_index}"

    @property
    def parent(self) -> str:
        return f"{self.parent_policy}/{self.parent_class}" if self.parent_class else ""

    @property
    def path(self) -> str:
        """The class's place in the policy tree: ``[parent policy/parent
        class/]policy/class``."""
        own = f"{self.policy}/{self.name}"
        return f"{self.parent}/{own}" if self.parent else own


@dataclass
class _Config:
    policies: frozenset[tuple[str, int]]
    classes: list[QosClass]
    # Every class map instance of the object table (control plane ones too).
    class_objects: frozenset[str]
    loaded_at: float
    stale: bool = False


# ``{host_id: its configuration}``
_CONFIGS: dict[int, _Config] = {}


def _int_rows(walked: dict[str, Any], column: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for index, raw in sh.rows_by_index(walked, column).items():
        number = snmp_int(raw)
        if number is not None:
            out[index] = number
    return out


def _text_rows(walked: dict[str, Any], column: str) -> dict[str, str]:
    return {index: sh.text(raw) for index, raw in sh.rows_by_index(walked, column).items()}


def build_classes(
    policies: dict[str, int],
    if_types: dict[str, int],
    directions: dict[str, int],
    config_index: dict[str, int],
    object_type: dict[str, int],
    parent: dict[str, int],
    policy_names: dict[str, str],
    class_names: dict[str, str],
    priority_enabled: dict[str, int],
) -> list[QosClass]:
    """The class rows of the walked configuration (each argument ``{row
    index: value}`` of one column), sorted by interface, direction, policy
    and object index. Control plane policies and classes whose interface,
    direction or policy map is not known are left out."""
    children: dict[tuple[str, str], list[str]] = {}
    for index, parent_object in parent.items():
        policy_index, _, object_index = index.partition(".")
        children.setdefault((policy_index, str(parent_object)), []).append(object_index)

    def cfg_of(policy_index: str, object_index: str) -> str:
        return str(config_index.get(f"{policy_index}.{object_index}", ""))

    def type_of(policy_index: str, object_index: str) -> int | None:
        return object_type.get(f"{policy_index}.{object_index}")

    classes: list[QosClass] = []
    for index, kind in object_type.items():
        if kind != OBJ_CLASSMAP:
            continue
        policy_index, _, object_index = index.partition(".")
        if_index = policies.get(policy_index)
        direction = DIRECTIONS.get(directions.get(policy_index, 0))
        if_type = if_types.get(policy_index, IF_TYPE_MAIN)
        if if_index is None or direction is None or if_type == IF_TYPE_CONTROL_PLANE:
            continue
        map_object = str(parent.get(index, 0))
        if type_of(policy_index, map_object) != OBJ_POLICYMAP:
            continue
        policy = policy_names.get(cfg_of(policy_index, map_object), "")
        name = class_names.get(cfg_of(policy_index, object_index), "")
        if not policy or not name:
            continue
        parent_policy = parent_class = ""
        outer_class = str(parent.get(f"{policy_index}.{map_object}", 0))
        if outer_class != "0" and type_of(policy_index, outer_class) == OBJ_CLASSMAP:
            parent_class = class_names.get(cfg_of(policy_index, outer_class), "")
            outer_map = str(parent.get(f"{policy_index}.{outer_class}", 0))
            parent_policy = policy_names.get(cfg_of(policy_index, outer_map), "")
        queue_object = police_object = ""
        priority = False
        for child in sorted(children.get((policy_index, object_index), []), key=oid_sort_key):
            child_type = type_of(policy_index, child)
            if child_type == OBJ_QUEUEING and not queue_object:
                queue_object = child
                priority = priority_enabled.get(cfg_of(policy_index, child)) == TRUTH_TRUE
            elif child_type == OBJ_POLICE and not police_object:
                police_object = child
        classes.append(
            QosClass(
                policy_index=policy_index,
                object_index=object_index,
                if_index=if_index,
                if_type=if_type,
                direction=direction,
                policy=policy,
                name=name,
                parent_policy=parent_policy,
                parent_class=parent_class,
                priority_queue=priority,
                queue_object=queue_object,
                police_object=police_object,
            )
        )
    classes.sort(key=lambda c: (c.if_index, c.direction, oid_sort_key(c.policy_index), oid_sort_key(c.object_index)))
    return classes


async def _read_config(walk: sh.Walk, policies: dict[str, int]) -> tuple[list[QosClass], frozenset[str]] | None:
    """The class rows from the configuration tables, and the instance of
    every class map object (control plane ones too); None when a walk was
    not read."""
    walked: dict[str, dict[str, Any]] = {}
    for column in CONFIG_COLUMNS:
        rows = await sh.walk_column(walk, column)
        if rows is None:
            return None
        walked[column] = rows
    object_type = _int_rows(walked[OBJ_TYPE], OBJ_TYPE)
    classes = build_classes(
        policies,
        _int_rows(walked[SP_IF_TYPE], SP_IF_TYPE),
        _int_rows(walked[SP_DIRECTION], SP_DIRECTION),
        _int_rows(walked[OBJ_CONFIG_INDEX], OBJ_CONFIG_INDEX),
        object_type,
        _int_rows(walked[OBJ_PARENT], OBJ_PARENT),
        _text_rows(walked[POLICY_MAP_NAME], POLICY_MAP_NAME),
        _text_rows(walked[CLASS_MAP_NAME], CLASS_MAP_NAME),
        _int_rows(walked[QUEUEING_PRIORITY_ENABLED], QUEUEING_PRIORITY_ENABLED),
    )
    return classes, frozenset(index for index, kind in object_type.items() if kind == OBJ_CLASSMAP)


def config_due(config: _Config | None, policies: frozenset[tuple[str, int]], now: float) -> bool:
    """Whether the configuration is read again: none kept, the service
    policies changed, the counters disagreed with it, or it is older than
    ``CONFIG_TTL_SECONDS``."""
    return config is None or config.stale or config.policies != policies or now - config.loaded_at >= CONFIG_TTL_SECONDS


# ── Counters and rates ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Counters:
    pre: int | None = None
    post: int | None = None
    drop_bytes: int | None = None
    drop_pkts: int | None = None
    no_buf: int | None = None
    queue_depth: int | None = None
    queue_discards: int | None = None
    conformed: int | None = None
    exceeded: int | None = None
    violated: int | None = None


_COUNTER_FIELDS = (
    "pre",
    "post",
    "drop_bytes",
    "drop_pkts",
    "no_buf",
    "queue_discards",
    "conformed",
    "exceeded",
    "violated",
)


@dataclass
class _Previous:
    path: str
    counters: Counters
    at: float


# ``{host_id: {class instance: its last counters}}`` (saved: ``MEMORY``).
_COUNTERS: dict[int, dict[str, _Previous]] = {}


def class_rates(previous: _Previous | None, current: Counters, path: str, now: float) -> dict[str, float | None]:
    """A class's rates since its previous read: None each when there is no
    previous read of the same class, or a counter went back (a reset or a
    cleared counter: the 64-bit counters do not wrap)."""
    out: dict[str, float | None] = {
        "offered_bps": None,
        "post_bps": None,
        "drop_bps": None,
        "drop_pps": None,
        "drop_pct": None,
        "nobuf_drop_pps": None,
        "queue_discard_pps": None,
        "police_conformed_bps": None,
        "police_exceeded_bps": None,
        "police_violated_bps": None,
    }
    if previous is None or previous.path != path:
        return out
    seconds = now - previous.at
    for name in _COUNTER_FIELDS:
        new, old = getattr(current, name), getattr(previous.counters, name)
        if new is not None and old is not None and new < old:
            return out  # a reset: the whole interval is unusable
    if seconds <= 0:
        return out

    def rate(name: str, scale: int = 1) -> float | None:
        value = counter_rate(getattr(current, name), getattr(previous.counters, name), seconds)
        return None if value is None else value * scale

    out.update(
        offered_bps=rate("pre", 8),
        post_bps=rate("post", 8),
        drop_bps=rate("drop_bytes", 8),
        drop_pps=rate("drop_pkts"),
        nobuf_drop_pps=rate("no_buf"),
        queue_discard_pps=rate("queue_discards"),
        police_conformed_bps=rate("conformed", 8),
        police_exceeded_bps=rate("exceeded", 8),
        police_violated_bps=rate("violated", 8),
    )
    offered, dropped = out["offered_bps"], out["drop_bps"]
    if offered is not None and dropped is not None:
        if offered > 0:
            out["drop_pct"] = min(100.0, dropped * 100.0 / offered)
        elif dropped == 0:
            out["drop_pct"] = 0.0
    return out


def _counters_of(values: dict[str, dict[str, Any]], cls: QosClass) -> Counters:
    def at(column: str, instance: str) -> int | None:
        return snmp_int(values.get(column, {}).get(instance)) if instance else None

    queue = f"{cls.policy_index}.{cls.queue_object}" if cls.queue_object else ""
    police = f"{cls.policy_index}.{cls.police_object}" if cls.police_object else ""
    return Counters(
        pre=at(CM_PRE_POLICY_BYTE64, cls.instance),
        post=at(CM_POST_POLICY_BYTE64, cls.instance),
        drop_bytes=at(CM_DROP_BYTE64, cls.instance),
        drop_pkts=at(CM_DROP_PKT64, cls.instance),
        no_buf=at(CM_NO_BUF_DROP_PKT64, cls.instance),
        queue_depth=at(QUEUE_CURRENT_DEPTH, queue),
        queue_discards=at(QUEUE_DISCARD_PKT64, queue),
        conformed=at(POLICE_CONFORMED_BYTE64, police),
        exceeded=at(POLICE_EXCEEDED_BYTE64, police),
        violated=at(POLICE_VIOLATED_BYTE64, police),
    )


async def _walk_counters(walk: sh.Walk, classes: list[QosClass]) -> dict[str, dict[str, Any]] | None:
    """The counter columns walked whole: ``{column: {instance: value}}``;
    the queueing and police columns only when a class has such an action."""
    columns: list[str] = list(CM_COLUMNS)
    if any(c.queue_object for c in classes):
        columns.extend(QUEUE_COLUMNS)
    if any(c.police_object for c in classes):
        columns.extend(POLICE_COLUMNS)
    out: dict[str, dict[str, Any]] = {}
    for column in columns:
        rows = await sh.walk_column(walk, column)
        if rows is None:
            return None
        out[column] = sh.rows_by_index(rows, column)
    return out


async def _get_counters(get: sh.Get, classes: list[QosClass]) -> dict[str, dict[str, Any]] | None:
    """The counters of just these classes, by GET (a host over the class
    cap); None when a GET went unanswered."""
    wanted: list[tuple[str, str]] = []
    for cls in classes:
        wanted.extend((column, cls.instance) for column in CM_COLUMNS)
        if cls.queue_object:
            wanted.extend((column, f"{cls.policy_index}.{cls.queue_object}") for column in QUEUE_COLUMNS)
        if cls.police_object:
            wanted.extend((column, f"{cls.policy_index}.{cls.police_object}") for column in POLICE_COLUMNS)
    answers = await sh.get_all(get, [f"{column}.{instance}" for column, instance in wanted])
    if answers is None:
        return None
    out: dict[str, dict[str, Any]] = {}
    for column, instance in wanted:
        value = answers.get(f"{column}.{instance}")
        if snmp_int(value) is not None:
            out.setdefault(column, {})[instance] = value
    return out


# ── The read ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CbQosReader:
    """The read of CISCO-CLASS-BASED-QOS-MIB (see the module docstring).
    ``max_classes``: the class cap of the read."""

    key: str = SOURCE_KEY
    vendor: str = VENDOR
    kinds: frozenset[str] = frozenset({"qos_class"})
    max_classes: int = 200

    async def read(self, get: sh.Get, walk: sh.Walk, host_id: int) -> dict[str, Any] | None:
        walked = await sh.walk_column(walk, SP_IF_INDEX)
        if walked is None:
            return None
        policies = _int_rows(walked, SP_IF_INDEX)
        if not policies:
            _CONFIGS.pop(host_id, None)
            _COUNTERS.pop(host_id, None)
            return sh.empty_table(self.key, self.vendor)
        now = time.monotonic()
        policy_set = frozenset(policies.items())
        config = _CONFIGS.get(host_id)
        if config is None or config_due(config, policy_set, now):
            loaded = await _read_config(walk, policies)
            if loaded is None:
                return None
            config = _Config(policy_set, loaded[0], loaded[1], now)
            _CONFIGS[host_id] = config
        selected = config.classes[: max(1, self.max_classes)]
        truncated = len(config.classes) - len(selected)
        if truncated:
            values = await _get_counters(get, selected)
        else:
            values = await _walk_counters(walk, selected)
        if values is None:
            return None
        # A class the cache does not know in the walked counters (a class
        # added to an attached policy map): the configuration is read again
        # at the next read. A class gone from them is left out of this one.
        if set(values.get(CM_PRE_POLICY_BYTE64, {})) - config.class_objects:
            config.stale = True
        items = settle(host_id, selected, values, now)
        return {
            "source": self.key,
            "vendor": self.vendor,
            "items": items,
            "class_count": len(config.classes),
            "truncated": truncated,
        }


def settle(host_id: int, classes: list[QosClass], values: dict[str, dict[str, Any]], now: float) -> list[dict]:
    """The class rows of one read with their rates against the previous
    read; updates the counter memory. A class missing from the counters is
    left out."""
    previous = _COUNTERS.get(host_id, {})
    current: dict[str, _Previous] = {}
    items: list[dict[str, Any]] = []
    for cls in classes:
        if cls.instance not in values.get(CM_PRE_POLICY_BYTE64, {}):
            continue
        counters = _counters_of(values, cls)
        rates = class_rates(previous.get(cls.instance), counters, cls.path, now)
        current[cls.instance] = _Previous(cls.path, counters, now)
        items.append(
            {
                "policy_index": cls.policy_index,
                "object_index": cls.object_index,
                "if_index": cls.if_index,
                "if_type": IF_TYPES.get(cls.if_type, f"type {cls.if_type}"),
                "if_name": "",
                "direction": cls.direction,
                "policy": cls.policy,
                "class": cls.name,
                "parent_policy": cls.parent_policy,
                "parent_class": cls.parent_class,
                "parent": cls.parent,
                "path": cls.path,
                "priority_queue": cls.priority_queue,
                "queue_depth_bytes": counters.queue_depth,
                "policed": bool(cls.police_object),
                **rates,
            }
        )
    _COUNTERS[host_id] = current
    return items


# ── Alert streaks ───────────────────────────────────────────────────────────

# ``{host_id: {item key: reads in a row with drops}}`` (saved: ``MEMORY``).
_STREAKS: dict[int, dict[str, int]] = {}
# ``{host_id: monotonic time of the last read}`` (in process only: after a
# start the first poll reads QoS, against the saved counters when fresh).
_LAST_READ: dict[int, float] = {}

_COUNTER_NAMES = tuple(f.name for f in fields(Counters))


class _QosMemory:
    """The last read of a host as one row for ``netcontrol.health_memory``
    (kind ``read``, key ``last``, the read's time): value ``{"counters":
    {class instance: [class path, *its counters in Counters order]},
    "streaks": {item key: reads in a row with drops}}``. Put back only
    while fresh (``poll_schedule.saved_state_fresh`` of the QoS and the
    global poll interval)."""

    name = "qos"

    def dump(self, host_id: int) -> dict[tuple[str, str], tuple[Any, float | None]]:
        counters = _COUNTERS.get(host_id) or {}
        streaks = _STREAKS.get(host_id) or {}
        at = max((p.at for p in counters.values()), default=_LAST_READ.get(host_id))
        if (not counters and not streaks) or at is None:
            return {}
        value = {
            "counters": {
                instance: [p.path, *(getattr(p.counters, name) for name in _COUNTER_NAMES)]
                for instance, p in counters.items()
            },
            "streaks": dict(streaks),
        }
        return {("read", "last"): (value, at)}

    def restore(self, host_id: int, kind: str, key: str, value: Any, at: float | None) -> bool:
        if (kind, key) != ("read", "last") or at is None or not isinstance(value, dict):
            return False
        polls = poll_schedule.global_interval(state.MONITORING_CONFIG, state.MONITORING_DEFAULTS["interval_seconds"])
        if not poll_schedule.saved_state_fresh(time.monotonic() - at, settings().interval_seconds, polls):
            return False
        counters: dict[str, _Previous] = {}
        for instance, row in (value.get("counters") or {}).items():
            if (
                isinstance(row, list)
                and len(row) == len(_COUNTER_NAMES) + 1
                and isinstance(row[0], str)
                and all(v is None or isinstance(v, int) for v in row[1:])
            ):
                counters[str(instance)] = _Previous(row[0], Counters(**dict(zip(_COUNTER_NAMES, row[1:]))), at)
        streaks = {str(k): v for k, v in (value.get("streaks") or {}).items() if isinstance(v, int) and v > 0}
        if counters:
            _COUNTERS.setdefault(host_id, counters)
        if streaks:
            _STREAKS.setdefault(host_id, streaks)
        return True


MEMORY = _QosMemory()
health_memory.register(MEMORY)


def interface_label(item: dict[str, Any]) -> str:
    """The interface of a class row as named in keys and labels: its name,
    and for an attachment that is not a whole interface or subinterface its
    kind and policy index (several per interface)."""
    name = str(item.get("if_name") or f"ifIndex {item.get('if_index')}")
    if item.get("if_type") in (IF_TYPES[IF_TYPE_MAIN], IF_TYPES[IF_TYPE_SUB]):
        return name
    return f"{name} {item.get('if_type')} #{item.get('policy_index')}"


def item_key(item: dict[str, Any]) -> str:
    return f"{interface_label(item)}:{item['direction']}:{item['path']}"


def alert_key(host_id: int, item: dict[str, Any]) -> str:
    """The dedup key of a class's drop alert."""
    return f"{host_id}:{ALERT_METRIC}:{item_key(item)}"


def labels_json(item: dict[str, Any]) -> str:
    """The labels of a class's samples (sorted keys: one series per class)."""
    return series_labels(interface_label(item), item["direction"], item["policy"], item["class"], item["parent"])


def series_labels(if_name: str, direction: str, policy: str, cls: str, parent: str) -> str:
    return json.dumps(
        {"if_name": if_name, "direction": direction, "policy": policy, "class": cls, "parent": parent},
        sort_keys=True,
    )


def evaluate(host_id: int, items: list[dict[str, Any]], conf: Settings) -> None:
    """Mark each class row with its alert state (``priority``,
    ``condition``: whether it drops past its threshold this read, None when
    not known; ``streak`` and ``alerting``) and keep the streaks."""
    previous = _STREAKS.get(host_id, {})
    streaks: dict[str, int] = {}
    for item in items:
        key = item_key(item)
        priority = bool(item["priority_queue"]) or priority_by_name(item["class"], conf.priority_patterns)
        item["priority"] = priority
        watched = priority or conf.alert_class_default or not is_default_class(item["class"])
        drop_bps, drop_pct = item.get("drop_bps"), item.get("drop_pct")
        condition: bool | None
        if not watched:
            condition = False
        elif drop_bps is None:
            condition = None
        elif priority:
            condition = drop_bps > 0
        else:
            condition = drop_pct is not None and drop_pct >= conf.drop_pct and drop_bps >= conf.min_bps
        if condition is None:
            streak = previous.get(key, 0)
        else:
            streak = previous.get(key, 0) + 1 if condition else 0
        if streak:
            streaks[key] = streak
        item["condition"] = condition
        item["streak"] = streak
        item["alerting"] = bool(condition) and streak >= conf.consecutive
        item["watched"] = watched
    _STREAKS[host_id] = streaks


def summary(items: list[dict[str, Any]]) -> dict[str, float | None]:
    """The whole-host rule metrics of a read: None when no class had a rate."""
    pcts = [float(i["drop_pct"]) for i in items if i.get("drop_pct") is not None and not is_default_class(i["class"])]
    priority = [float(i["drop_bps"]) for i in items if i.get("priority") and i.get("drop_bps") is not None]
    return {
        DROP_PCT_MAX_METRIC: max(pcts) if pcts else None,
        PRIORITY_DROP_METRIC: sum(priority) if priority else None,
    }


def forget_all() -> None:
    """Drop every per-host memory (tests)."""
    _CONFIGS.clear()
    _COUNTERS.clear()
    _STREAKS.clear()
    _LAST_READ.clear()


def due(host_id: int, now: float, interval: float) -> bool:
    """Whether the host's QoS read is due: never read in this process, or
    its last read is about ``interval`` old (a tenth early: a poll that
    comes a few seconds early is not pushed a whole poll later)."""
    return now - _LAST_READ.get(host_id, _NEVER) >= interval * 0.9


WalkTable = Callable[..., Awaitable[tuple[dict, bool]]]


def disabled_state() -> dict[str, Any]:
    """The state of a read switched off: no class; clears the open alerts."""
    return {**sh.empty_table(SOURCE_KEY, VENDOR), "disabled": True}


async def read_in_poll(
    host_id: int,
    device_type: str | None,
    get: sh.Get,
    walk_table: WalkTable,
    if_details: list[dict] | None = None,
    *,
    now: float | None = None,
) -> dict[str, Any] | None:
    """The poll's QoS read of a host (the module docstring): its state, or
    None when it is not the host's turn, the platform is not read, or the
    read did not complete. Never raises."""
    if str(device_type or "").strip().lower() not in QOS_DEVICE_TYPES:
        return None
    conf = settings()
    now = time.monotonic() if now is None else now
    if not due(host_id, now, conf.interval_seconds):
        return None
    _LAST_READ[host_id] = now
    if not conf.enabled:
        _CONFIGS.pop(host_id, None)
        _COUNTERS.pop(host_id, None)
        _STREAKS.pop(host_id, None)
        return disabled_state()
    reader = CbQosReader(max_classes=conf.max_classes)

    async def capped(oid: str) -> tuple[dict, bool]:
        return await walk_table(oid, CONFIG_WALK_MAX_ROWS)

    try:
        table, confirmed = await health_checks._read_source(reader, host_id, get, capped)
    except Exception as exc:  # noqa: BLE001 - a QoS read never fails the poll
        LOGGER.warning("qos: read of host %s failed: %s", host_id, type(exc).__name__)
        return None
    if table is None:
        return None
    if sh.is_empty(table):
        # Read empty: "no service policy" only once confirmed (health_checks).
        return table if confirmed and all(confirmed) else None
    names = {int(i.get("if_index") or 0): str(i.get("name") or "") for i in if_details or []}
    items = table["items"]
    for item in items:
        item["if_name"] = names.get(int(item["if_index"]), "")
    evaluate(host_id, items, conf)
    table.update(summary(items))
    table["read_at"] = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    return table


# ── The poll result: alerts, metrics, samples, storage ──────────────────────


def _state(res: dict) -> dict[str, Any]:
    state_ = res.get(RESULT_KEY) or {}
    return state_ if state_ and not state_.get("empty") else {}


def _message(item: dict[str, Any]) -> str:
    where = f"{item['direction']} on {interface_label(item)}"
    parent = f", in {item['parent']}" if item.get("parent") else ""
    rate = format_value(float(item.get("drop_bps") or 0.0))
    pct = item.get("drop_pct")
    offered = format_value(float(item.get("offered_bps") or 0.0))
    share = f" ({format_value(float(pct))}% of {offered} b/s offered)" if pct is not None else ""
    kind = "Priority QoS class" if item.get("priority") else "QoS class"
    return (
        f"{kind} {item['class']} (policy {item['policy']}{parent}, {where}) dropping {rate} b/s{share} "
        f"for {item['streak']} reads"
    )


def alert_checks(host_id: int, res: dict) -> list[dict[str, Any]]:
    """One ``qos_class_drops`` alert per class whose drops held long enough
    (``evaluate``), in the shape of the poll's built-in checks."""
    conf = settings()
    checks: list[dict[str, Any]] = []
    for item in _state(res).get("items") or []:
        if not item.get("alerting"):
            continue
        priority = bool(item.get("priority"))
        checks.append(
            {
                "metric": ALERT_METRIC,
                "alert_type": ALERT_TYPE,
                "message": _message(item),
                "severity": "critical" if priority else "warning",
                "value": float(item.get("drop_pct") if item.get("drop_pct") is not None else 0.0),
                "threshold": 0.0 if priority else conf.drop_pct,
                "dedup_key": alert_key(host_id, item),
            }
        )
    return checks


def cleared_keys(host_id: int, res: dict, open_keys: Iterable[str]) -> list[str]:
    """Of the host's open ``qos_class_drops`` alerts, the ones a QoS read
    clears: every one but those of classes still alerting, still dropping
    past their threshold (a streak building again, after a restart that
    could not put it back), or with no rate this read. A poll with no QoS
    read clears none; an empty read (no service policy, or the read
    switched off) clears all."""
    state_ = res.get(RESULT_KEY)
    if not state_:
        return []
    keep = {
        alert_key(host_id, item)
        for item in state_.get("items") or []
        if item.get("alerting") or item.get("condition") is not False
    }
    prefix = f"{host_id}:{ALERT_METRIC}:"
    return sorted(k for k in open_keys if k.startswith(prefix) and k not in keep and parse_rule_alert_key(k) is None)


def metric_value(res: dict, metric: str) -> float | None:
    """A whole-host rule metric of the poll's QoS read; None when the poll
    did not read QoS (not its turn) or no class had a rate."""
    value = _state(res).get(metric)
    return None if value is None else float(value)


def metric_sample_rows(res: dict) -> list[tuple]:
    """``(host_id, metric, labels, value)`` rows of a QoS read: each class's
    ``CLASS_METRICS`` and the two whole-host metrics."""
    current = _state(res)
    rows: list[tuple] = []
    host_id = res["host_id"]
    for item in current.get("items") or []:
        labels = labels_json(item)
        for metric, name in CLASS_METRIC_FIELDS.items():
            value = item.get(name)
            if value is not None:
                rows.append((host_id, metric, labels, float(value)))
    for metric in sorted(METRICS):
        value = current.get(metric)
        if value is not None:
            rows.append((host_id, metric, "{}", float(value)))
    return rows


_SNAPSHOT_FIELDS = (
    "if_index",
    "if_name",
    "if_type",
    "direction",
    "policy",
    "class",
    "parent_policy",
    "parent_class",
    "parent",
    "path",
    "priority",
    "priority_queue",
    "policed",
    "offered_bps",
    "post_bps",
    "drop_bps",
    "drop_pps",
    "drop_pct",
    "nobuf_drop_pps",
    "queue_depth_bytes",
    "queue_discard_pps",
    "police_conformed_bps",
    "police_exceeded_bps",
    "police_violated_bps",
    "streak",
    "alerting",
    "watched",
)


def snapshot(state_: dict[str, Any]) -> dict[str, Any]:
    """What is kept of a read for the API: the class rows and the counts."""
    classes = []
    for item in state_.get("items") or []:
        row = {name: item.get(name) for name in _SNAPSHOT_FIELDS}
        row["interface"] = interface_label(item)
        row["labels"] = labels_json(item)
        classes.append(row)
    return {
        "read_at": state_.get("read_at"),
        "class_count": int(state_.get("class_count") or len(classes)),
        "truncated": int(state_.get("truncated") or 0),
        "classes": classes,
    }


async def record_poll(host: dict, res: dict) -> None:
    """Keep the newest QoS read of the host (``qos_snapshots``) for the
    device page and the fleet view; an empty read (no service policy, or
    the read switched off) drops it. A poll with no QoS read changes
    nothing. Never raises."""
    state_ = res.get(RESULT_KEY)
    if not state_:
        return
    try:
        if state_.get("empty"):
            await db.delete_qos_snapshot(int(host["id"]))
        else:
            await db.upsert_qos_snapshot(int(host["id"]), snapshot(state_))
    except Exception as exc:  # noqa: BLE001 - storage never fails the poll
        LOGGER.warning("qos: storing the read of host %s failed: %s", host.get("id"), type(exc).__name__)


def top_dropping(snapshots: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """The classes dropping the most bits per second across ``snapshots``
    (``list_qos_snapshots`` rows), at most ``limit``."""
    rows: list[dict[str, Any]] = []
    for snap in snapshots:
        for cls in (snap.get("detail") or {}).get("classes") or []:
            if (cls.get("drop_bps") or 0) > 0:
                rows.append(
                    {
                        "host_id": snap["host_id"],
                        "hostname": snap.get("hostname") or "",
                        "read_at": snap.get("read_at"),
                        **cls,
                    }
                )
    rows.sort(key=lambda r: (-float(r.get("drop_bps") or 0), r["host_id"], str(r.get("labels"))))
    return rows[:limit]
