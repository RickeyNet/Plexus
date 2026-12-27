"""Critical interfaces and per-interface alert rules: pure logic.

No database and no I/O. ``netcontrol.routes.monitoring`` loads the flagged
interfaces and the neighbor links, feeds each poll's interface table and
rates through these functions and raises or resolves the alerts.

**Critical interfaces.** An operator flags interfaces of a host as critical
(``critical_interfaces``, keyed by interface name: an ifIndex can renumber
after a reboot). With the monitoring setting ``critical_links_auto`` on, an
interface with a CDP or LLDP neighbor that resolved to an inventory host is
critical too. Names are compared through ``normalize_interface_name``
(``GigabitEthernet1/0/1`` and ``Gi1/0/1`` are the same interface). A
critical interface that reads ``down`` raises ``CRITICAL_DOWN_METRIC``, one
alert per interface; so does a flagged one missing from the interface table.

**Per-interface rule metrics** (``INTERFACE_METRICS``): a rule on one of
them is evaluated once per interface it selects (``rule_selects``), with
one alert per interface (``interface_alert_key``) and at most
``MAX_ALERTS_PER_RULE`` open per host and rule, plus one summary alert
(``summary_alert_key``) when more interfaces match.

Each value has three outcomes (``interface_reading``): a number to test,
``GONE`` (the condition cannot hold: an ``admin_down`` interface for
``if_down``, an interface that is not up for the rate metrics; its alert
resolves), or ``None`` (not read: the first poll of an interface, a counter
reset, speed 0 for utilization; nothing changes).
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Final

import routes.database as db

# ── Interface names ──────────────────────────────────────────────────────────

_IFACE_ABBREV = [
    (re.compile(r"twentyfivegige(?:thernet)?", re.I), "25g"),
    (re.compile(r"hundredgige(?:thernet)?", re.I), "100g"),
    (re.compile(r"fortygigabitethernet", re.I), "40g"),
    (re.compile(r"tengigabitethernet", re.I), "te"),
    (re.compile(r"twogigabitethernet", re.I), "2g"),
    (re.compile(r"fivegigabitethernet", re.I), "5g"),
    (re.compile(r"gigabitethernet", re.I), "gi"),
    (re.compile(r"fastethernet", re.I), "fa"),
    (re.compile(r"port-channel", re.I), "po"),
    (re.compile(r"ethernet", re.I), "eth"),
]


def normalize_interface_name(name: str) -> str:
    """Canonicalize an interface name for comparison.

    E.g. 'GigabitEthernet1/0/46' and 'Gi1/0/46' both become 'gi1/0/46'.
    """
    n = name.strip().lower().replace(" ", "")
    for pattern, replacement in _IFACE_ABBREV:
        n = pattern.sub(replacement, n)
    return n


# Short forms ``show cdp neighbors`` and SNMP print that the list above leaves
# (``Gig 1/0/1``, ``Twe1/0/1``), by what the long name becomes.
_SHORT_PREFIXES = {
    "gig": "gi",
    "ten": "te",
    "fas": "fa",
    "et": "eth",
    "tw": "2g",
    "two": "2g",
    "fi": "5g",
    "fiv": "5g",
    "twe": "25g",
    "fo": "40g",
    "for": "40g",
    "hu": "100g",
    "hun": "100g",
}
_LEADING_LETTERS = re.compile(r"[a-z]+(?=\d)")


def port_key(name: str) -> str:
    """The key a port is remembered by (``netcontrol.port_links``):
    ``normalize_interface_name`` with the short forms neighbor tables print
    folded in, so ``Gig 1/0/1`` and ``GigabitEthernet1/0/1`` are one port."""
    key = normalize_interface_name(name)
    return _LEADING_LETTERS.sub(lambda m: _SHORT_PREFIXES.get(m.group(0), m.group(0)), key, count=1)


# ── Metrics ──────────────────────────────────────────────────────────────────

IF_DOWN_METRIC: Final = "if_down"
UTILIZATION_METRIC: Final = "if_utilization_pct"
IN_RATE_METRIC: Final = "if_in_rate_bps"
OUT_RATE_METRIC: Final = "if_out_rate_bps"
# The bit rates and utilization, from the octet counters (interface_ts).
TRAFFIC_METRICS: tuple[str, ...] = (IN_RATE_METRIC, OUT_RATE_METRIC, UTILIZATION_METRIC)
# Errors and discards per second, the names the poll stores as samples.
ERROR_RATE_METRICS: tuple[str, ...] = db.INTERFACE_ERROR_RATE_METRICS
# The members of a port-channel bundled now (netcontrol/layer2_health.py):
# read on the port-channels only, whatever their status.
LACP_ACTIVE_METRIC: Final = "lacp_active_members"
# Judged once a day from the stored daily history, never at a poll
# (netcontrol/capacity_alerts.py): the newest day's 95th percentile
# utilization, and the days until the capacity trend reaches the rule's
# ``capacity_threshold_pct``.
UTILIZATION_P95_METRIC: Final = "if_utilization_p95"
DAYS_TO_THRESHOLD_METRIC: Final = "if_days_to_threshold"
CAPACITY_METRICS: tuple[str, ...] = (UTILIZATION_P95_METRIC, DAYS_TO_THRESHOLD_METRIC)
DEFAULT_CAPACITY_THRESHOLD_PCT: Final = 80.0
MAX_CAPACITY_THRESHOLD_PCT: Final = 1000.0
# Every metric a rule evaluates per interface.
INTERFACE_METRICS: tuple[str, ...] = (
    (IF_DOWN_METRIC, UTILIZATION_METRIC, IN_RATE_METRIC, OUT_RATE_METRIC)
    + tuple(ERROR_RATE_METRICS)
    + (LACP_ACTIVE_METRIC,)
    + CAPACITY_METRICS
)

CRITICAL_DOWN_METRIC: Final = "interface_critical_down"
CRITICAL_DOWN_ALERT_TYPE: Final = "status"
CRITICAL_DOWN_SEVERITY: Final = "critical"

# The open per-interface alerts of one rule on one host; beyond it, one
# summary alert says how many more interfaces match.
MAX_ALERTS_PER_RULE: Final = 25

# A rule's interface selection.
SCOPE_ALL: Final = "all"
SCOPE_CRITICAL: Final = "critical"
# A value of the interface_down_alert_scope setting only, not of a rule.
SCOPE_NETWORK_LINKS: Final = "network_links"
SCOPES: tuple[str, ...] = (SCOPE_ALL, SCOPE_CRITICAL)
MAX_MATCH_LENGTH: Final = 128

# The flagged interfaces of a host (PUT .../critical-interfaces).
MAX_NAME_LENGTH: Final = 128
MAX_CRITICAL_PER_HOST: Final = 500


def is_interface_metric(metric: str) -> bool:
    return metric in INTERFACE_METRICS


class _Gone:
    """The condition of a per-interface metric cannot hold (see the module
    docstring)."""

    def __repr__(self) -> str:
        return "GONE"


GONE: Final = _Gone()


def interface_reading(metric: str, iface: Mapping[str, Any], rates: Mapping[str, float | None] | None) -> Any:
    """The value of ``metric`` for one interface of a poll: a float, ``GONE``
    or None (not read). ``rates``: the interface's rates of this poll."""
    status = iface.get("status")
    if metric == IF_DOWN_METRIC:
        if status == "down":
            return 1.0
        if status == "up":
            return 0.0
        if status == "admin_down":
            return GONE
        return None
    if metric == LACP_ACTIVE_METRIC:
        # Not a port-channel, or its members not read this poll: no value. A
        # port-channel shut by an operator cannot fail.
        if status == "admin_down":
            return GONE
        members = iface.get(LACP_ACTIVE_METRIC)
        return None if members is None else float(members)
    if status != "up":
        return GONE
    value = (rates or {}).get(metric)
    return None if value is None else float(value)


def format_value(value: float) -> str:
    """A rule value in a message: whole numbers without decimals, others
    rounded to one decimal (three below 1, error rates are small)."""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.3g}" if abs(value) < 1 else f"{value:.1f}"


# ── Rule fields ──────────────────────────────────────────────────────────────


def validate_rule_fields(metric: str, scope: Any, match: Any) -> tuple[str, str]:
    """A rule's validated ``(interface_scope, interface_match)``.
    ``ValueError`` with the reason when they are not valid.

    For an interface metric the scope is ``all`` (the default) or
    ``critical`` and the match an optional glob of at most
    ``MAX_MATCH_LENGTH`` characters; for any other metric both are ''."""
    if scope is None:
        scope = ""
    if match is None:
        match = ""
    if not isinstance(scope, str) or not isinstance(match, str):
        raise ValueError("interface_scope and interface_match must be text")
    scope, match = scope.strip().lower(), match.strip()
    if not is_interface_metric(metric):
        if scope or match:
            raise ValueError(
                "interface_scope and interface_match apply only to the interface metrics: "
                + ", ".join(INTERFACE_METRICS)
            )
        return "", ""
    scope = scope or SCOPE_ALL
    if scope not in SCOPES:
        raise ValueError(f"interface_scope must be one of: {', '.join(SCOPES)}")
    if len(match) > MAX_MATCH_LENGTH:
        raise ValueError(f"interface_match must be at most {MAX_MATCH_LENGTH} characters")
    return scope, match


def capacity_threshold(metric: str, value: Any) -> float | None:
    """A rule's validated ``capacity_threshold_pct``: the utilization percent
    ``DAYS_TO_THRESHOLD_METRIC`` counts the days to (the default when not
    given), None for every other metric. ``ValueError`` with the reason."""
    if metric != DAYS_TO_THRESHOLD_METRIC:
        if value not in (None, ""):
            raise ValueError(f"capacity_threshold_pct applies only to {DAYS_TO_THRESHOLD_METRIC}")
        return None
    if value in (None, ""):
        return DEFAULT_CAPACITY_THRESHOLD_PCT
    try:
        number = float(value)
    except TypeError, ValueError:
        raise ValueError("capacity_threshold_pct must be a number") from None
    if not 0 < number <= MAX_CAPACITY_THRESHOLD_PCT:
        raise ValueError(
            f"capacity_threshold_pct must be above 0 and at most {format_value(MAX_CAPACITY_THRESHOLD_PCT)}"
        )
    return number


def rule_selects(scope: str, match: str, if_name: str, critical: bool) -> bool:
    """Whether a rule with this interface selection evaluates ``if_name``:
    the scope (``critical``: only a critical interface) and the optional
    case-insensitive glob (``Te*``, ``GigabitEthernet1/0/4?``) both hold."""
    if scope == SCOPE_CRITICAL and not critical:
        return False
    if match and not fnmatch.fnmatchcase(if_name.lower(), match.lower()):
        return False
    return True


def clean_flag_names(raw: Any) -> list[str]:
    """The names of a PUT of a host's critical interfaces: each 1 to
    ``MAX_NAME_LENGTH`` characters after trimming, at most
    ``MAX_CRITICAL_PER_HOST``, duplicates dropped (first one kept).
    ``ValueError`` with the reason otherwise."""
    if not isinstance(raw, list):
        raise ValueError("if_names must be a list of interface names")
    names: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("Each interface name must be text")
        name = item.strip()
        if not 1 <= len(name) <= MAX_NAME_LENGTH:
            raise ValueError(f"An interface name must be 1 to {MAX_NAME_LENGTH} characters")
        if name not in seen:
            seen.add(name)
            names.append(name)
    if len(names) > MAX_CRITICAL_PER_HOST:
        raise ValueError(f"At most {MAX_CRITICAL_PER_HOST} critical interfaces per host")
    return names


# ── Critical interfaces ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class CriticalSet:
    """A host's critical interfaces: the names an operator flagged, and the
    names of its neighbor links (only when ``critical_links_auto`` is on)."""

    manual: frozenset[str] = frozenset()
    links: frozenset[str] = frozenset()

    @cached_property
    def _manual_keys(self) -> frozenset[str]:
        return frozenset(normalize_interface_name(n) for n in self.manual)

    @cached_property
    def _all_keys(self) -> frozenset[str]:
        return self._manual_keys | frozenset(normalize_interface_name(n) for n in self.links)

    def is_critical(self, if_name: str) -> bool:
        return normalize_interface_name(if_name) in self._all_keys

    def listing(self, known_names: Iterable[str] = ()) -> list[dict[str, str]]:
        """``{"if_name", "source"}`` per critical interface, sorted by name:
        ``manual`` for a flagged one, ``link`` for one critical only through
        its neighbor link. A link name is shown as the interface table spells
        it when ``known_names`` (the host's interface names) has it."""
        spelled = {normalize_interface_name(n): n for n in known_names}
        rows = {name: "manual" for name in self.manual}
        for name in self.links:
            key = normalize_interface_name(name)
            if key in self._manual_keys:
                continue
            rows.setdefault(spelled.get(key, name), "link")
        return [{"if_name": name, "source": source} for name, source in sorted(rows.items())]


def build_critical_sets(
    flagged: Iterable[tuple[int, str]], linked: Iterable[tuple[int, str]] = ()
) -> dict[int, CriticalSet]:
    """Each host's ``CriticalSet`` from its flagged ``(host_id, if_name)``
    rows and its neighbor link ``(host_id, interface)`` rows."""
    manual: dict[int, set[str]] = {}
    links: dict[int, set[str]] = {}
    for host_id, name in flagged:
        if name:
            manual.setdefault(int(host_id), set()).add(name)
    for host_id, name in linked:
        if name and name.strip():
            links.setdefault(int(host_id), set()).add(name.strip())
    return {
        host_id: CriticalSet(frozenset(manual.get(host_id, ())), frozenset(links.get(host_id, ())))
        for host_id in set(manual) | set(links)
    }


def count_critical_down(down: Iterable[tuple[int, str]], critical: Mapping[int, CriticalSet]) -> dict[int, int]:
    """How many of each host's down interfaces (``(host_id, interface
    name)`` rows) are critical; a host with none is left out."""
    counts: dict[int, int] = {}
    for host_id, name in down:
        crit = critical.get(int(host_id))
        if crit is not None and crit.is_critical(name):
            counts[int(host_id)] = counts.get(int(host_id), 0) + 1
    return counts


def critical_down_checks(host_id: int, if_details: list[dict], critical: CriticalSet) -> list[dict[str, Any]]:
    """The built-in alerts of a host's critical interfaces for a poll that
    read its interface table: one per critical interface that reads
    ``down``, and one per flagged interface missing from the table, in the
    shape of the poll's built-in checks with their own ``dedup_key``. A link
    interface missing from the table raises nothing (the neighbor table may
    spell a port the interface table does not have)."""
    checks: list[dict[str, Any]] = []
    present: set[str] = set()
    for iface in if_details:
        name = str(iface.get("name") or "")
        present.add(normalize_interface_name(name))
        if iface.get("status") == "down" and critical.is_critical(name):
            checks.append(_critical_check(host_id, name, f"Critical interface {name} is down"))
    for name in sorted(critical.manual):
        if normalize_interface_name(name) not in present:
            checks.append(
                _critical_check(host_id, name, f"Critical interface {name} is missing from the interface table")
            )
    return checks


def _critical_check(host_id: int, if_name: str, message: str) -> dict[str, Any]:
    return {
        "metric": CRITICAL_DOWN_METRIC,
        "alert_type": CRITICAL_DOWN_ALERT_TYPE,
        "message": message,
        "severity": CRITICAL_DOWN_SEVERITY,
        "value": 1.0,
        "threshold": None,
        "dedup_key": critical_down_key(host_id, if_name),
    }


# The metric of an interface's flapping alert (``netcontrol.flapping``).
FLAPPING_METRIC: Final = "interface_flapping"


def flapping_key(host_id: int, if_name: str) -> str:
    return f"{host_id}:{FLAPPING_METRIC}:{if_name}"


def critical_down_key(host_id: int, if_name: str) -> str:
    return f"{host_id}:{CRITICAL_DOWN_METRIC}:{if_name}"


def interface_of_alert(dedup_key: str) -> tuple[int, str] | None:
    """The ``(host_id, interface name)`` a per-interface alert is about, from
    its dedup key: a critical interface down alert, a flapping alert or a rule
    alert on one interface. None for any other key (a rule's summary alert)."""
    parsed = parse_rule_alert_key(dedup_key)
    if parsed is not None:
        return (parsed.host_id, parsed.if_name) if parsed.if_name else None
    host, _, rest = dedup_key.partition(":")
    metric, _, if_name = rest.partition(":")
    if host.isdigit() and metric in (CRITICAL_DOWN_METRIC, FLAPPING_METRIC) and if_name:
        return int(host), if_name
    return None


def critical_down_cleared(host_id: int, checks: list[dict[str, Any]], open_keys: Iterable[str]) -> list[str]:
    """Of a host's open ``interface_critical_down`` alerts, the ones a poll
    that read the interface table clears: every key it did not raise again
    (the interface reads up or admin down, or is no longer critical)."""
    prefix = f"{host_id}:{CRITICAL_DOWN_METRIC}:"
    raised = {c["dedup_key"] for c in checks}
    return sorted(k for k in open_keys if k.startswith(prefix) and k not in raised and parse_rule_alert_key(k) is None)


# ── Rule alert keys ──────────────────────────────────────────────────────────

# The summary alert of a rule whose matches pass MAX_ALERTS_PER_RULE.
_SUMMARY_SUFFIX: Final = "#more"

# A rule alert's dedup key: host id, metric (never a ':'), rule id, then
# either nothing (a whole-host rule), the summary suffix, or ':' and the
# interface name (which may hold ':', '/', '.', spaces).
_RULE_ALERT_KEY_RE = re.compile(r"^(\d+):([^:]+):rule:(\d+)(?:(#more)|:(.+))?$")


@dataclass(frozen=True)
class RuleAlertKey:
    host_id: int
    metric: str
    rule_id: int
    if_name: str | None = None  # a per-interface alert
    summary: bool = False  # the summary alert past MAX_ALERTS_PER_RULE

    @property
    def per_interface(self) -> bool:
        return self.if_name is not None or self.summary


def rule_alert_key(host_id: int, metric: str, rule_id: int) -> str:
    return f"{host_id}:{metric}:rule:{rule_id}"


def interface_alert_key(host_id: int, metric: str, rule_id: int, if_name: str) -> str:
    return f"{rule_alert_key(host_id, metric, rule_id)}:{if_name}"


def summary_alert_key(host_id: int, metric: str, rule_id: int) -> str:
    return rule_alert_key(host_id, metric, rule_id) + _SUMMARY_SUFFIX


def parse_rule_alert_key(key: str) -> RuleAlertKey | None:
    """The parts of a rule alert's dedup key; None for any other key."""
    match = _RULE_ALERT_KEY_RE.match(key)
    if not match:
        return None
    return RuleAlertKey(
        host_id=int(match.group(1)),
        metric=match.group(2),
        rule_id=int(match.group(3)),
        if_name=match.group(5),
        summary=match.group(4) is not None,
    )


# ── One rule over a poll's interfaces ────────────────────────────────────────


@dataclass
class InterfaceRuleResult:
    """What one per-interface rule does at one poll of a host.

    ``fire``: ``(if_name, value)`` of the interfaces that get an alert
    (lowest ``if_index`` first, at most ``MAX_ALERTS_PER_RULE``); ``extra``:
    how many more interfaces would; ``keep``: the alert keys that stay as
    they are (a value not read, a condition still held below the rule's
    ``consecutive``, suppressed); ``streaks``: the new streak per interface
    name that the condition holds for; ``selected``: every interface name
    the rule evaluated."""

    fire: list[tuple[str, float]]
    extra: int
    keep: set[str]
    streaks: dict[str, int]
    selected: set[str]


def evaluate_interface_rule(
    host_id: int,
    rule: Mapping[str, Any],
    if_details: list[dict],
    if_rates: Mapping[int, Mapping[str, float | None]],
    critical: CriticalSet,
    streaks: Mapping[str, int],
    check: Callable[[float, str, float], bool],
) -> InterfaceRuleResult:
    """Evaluate a per-interface rule over a poll's interface table.

    ``streaks``: the previous streak per interface name; ``check``: the
    threshold test ``check(value, operator, threshold) -> bool``."""
    metric = str(rule["metric"])
    rule_id = int(rule["id"])
    scope = str(rule.get("interface_scope") or SCOPE_ALL)
    match = str(rule.get("interface_match") or "")
    need = max(1, int(rule.get("consecutive") or 1))
    firing: list[tuple[int, str, float]] = []
    keep: set[str] = set()
    new_streaks: dict[str, int] = {}
    selected: set[str] = set()
    for i, iface in enumerate(if_details):
        name = str(iface.get("name") or "")
        if not name or not rule_selects(scope, match, name, critical.is_critical(name)):
            continue
        selected.add(name)
        if_index = int(iface.get("if_index") or (i + 1))
        reading = interface_reading(metric, iface, if_rates.get(if_index))
        key = interface_alert_key(host_id, metric, rule_id, name)
        if reading is None:
            # Not read: the streak neither breaks nor grows, the alert stays.
            keep.add(key)
            if name in streaks:
                new_streaks[name] = streaks[name]
            continue
        if reading is GONE or not check(reading, rule.get("operator", ">="), float(rule["value"])):
            continue
        streak = streaks.get(name, 0) + 1
        new_streaks[name] = streak
        if streak < need:
            keep.add(key)
            continue
        firing.append((if_index, name, float(reading)))
    firing.sort(key=lambda f: (f[0], f[1]))
    return InterfaceRuleResult(
        fire=[(name, value) for _idx, name, value in firing[:MAX_ALERTS_PER_RULE]],
        extra=max(0, len(firing) - MAX_ALERTS_PER_RULE),
        keep=keep,
        streaks=new_streaks,
        selected=selected,
    )


def interface_rule_message(rule: Mapping[str, Any], if_name: str, value: float) -> str:
    message = (
        f"Rule '{rule['name']}': {if_name} {rule['metric']} = {format_value(value)} "
        f"{rule.get('operator', '>=')} {format_value(float(rule['value']))}"
    )
    if rule["metric"] == DAYS_TO_THRESHOLD_METRIC:
        threshold = rule.get("capacity_threshold_pct") or DEFAULT_CAPACITY_THRESHOLD_PCT
        message += f" (days until {format_value(float(threshold))}% utilization)"
    return message


def summary_message(rule: Mapping[str, Any], extra: int) -> str:
    return (
        f"Rule '{rule['name']}': {extra} more interface(s) match beyond the {MAX_ALERTS_PER_RULE} with "
        f"their own alert ({rule['metric']} {rule.get('operator', '>=')} {format_value(float(rule['value']))})"
    )
