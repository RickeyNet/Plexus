"""Read the condition behind a fix directly from one monitoring sample.

True means the fault is measured, False means all its parts are healthy.
None is inconclusive. Alert lifecycle, notification and streak decisions
are deliberately not inputs.
"""

from __future__ import annotations

import ipaddress
import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property

from netcontrol import alert_rule_conditions as conditions, cpu_memory, interface_rules, ipsec_health, snmp_health
from netcontrol.routes.metrics_engine import _parse_db_time, interface_capacities


def _definition(rule: dict) -> dict:
    return {key: rule.get(key) for key in (
        "id", "metric", "rule_type", "operator", "value", "interface_scope", "interface_match",
        "conditions", "consecutive", "reset_value", "critical_value", "duration_minutes",
    )}


def _utilization_basis(iface: dict) -> list | None:
    capacities = interface_capacities(iface)
    if not all(math.isfinite(n) and n > 0 for n in capacities):
        return None
    return [*capacities, iface.get("in_bandwidth_mbps"), iface.get("out_bandwidth_mbps")]


def _cli_pair(row: dict) -> str | None:
    """ISAKMP's destination can be local. Identify both ends of the same SA."""
    parts = (row.get("raw") or "").split()
    if len(parts) < 3 or parts[0] != row.get("peer"):
        return None
    try:
        dst, src = ipaddress.ip_address(parts[0]), ipaddress.ip_address(parts[1])
    except ValueError:
        return None
    if dst == src or dst.version != src.version or dst.is_unspecified or src.is_unspecified:
        return None
    # A trailing ACTIVE alone is not a healthy negotiation state.
    if row.get("status") == "up" and (
        parts[2].lower() not in ("qm_idle", "established", "active")
        or any(word.lower().strip("()") in ("deleted", "down", "inactive") for word in parts[3:])
    ):
        return None
    return f"{dst} {src}"


@dataclass
class PollHold(conditions.HoldState):
    """Provenance of the previous sample kept by a rate-of-change rule."""

    baseline_start: datetime | None = None
    baseline_basis: tuple | None = None


@dataclass
class PollEvidence:
    res: dict
    read: Callable[[dict, str], float | None]
    thresholds: dict
    critical: interface_rules.CriticalSet
    flapping: set[str]
    down_scope: str
    counted: set[str]
    rules: dict[int, dict] = field(default_factory=dict)
    previous: dict[int, tuple[float, datetime, datetime]] = field(default_factory=dict)

    @cached_property
    def ports(self) -> dict[str, dict]:
        """Only unambiguous names and indices can identify a port across reads."""
        if self.res.get("if_table_incomplete"):
            return {}
        rows = self.res["if_details"]
        names = [interface_rules.normalize_interface_name(i.get("name") or "") for i in rows]
        counts = Counter(names)
        indexes = Counter(i.get("if_index") for i in rows)
        ports = {}
        for iface, name in zip(rows, names, strict=True):
            index = iface.get("if_index")
            if name.startswith("ifindex-") and name.removeprefix("ifindex-").isdigit():
                continue  # generated from this same index, not an independent identity
            if name and counts[name] == 1 and type(index) is int and index > 0 and indexes[index] == 1:
                ports[iface["name"]] = iface
        return ports

    @cached_property
    def peers(self) -> dict[str, bool]:
        state = self.res.get(ipsec_health.RESULT_KEY) or {}
        items = [] if state.get("empty") else state.get("items") or []
        counts = Counter(str(i["index"]) for i in items)
        peers = {}
        for item in items:
            peer = str(item["index"])
            if counts[peer] == 1 and (item.get("class"), item.get("state")) in (
                (snmp_health.OK, ipsec_health.STATE_UP), (snmp_health.DOWN, ipsec_health.STATE_DOWN),
            ):
                key = snmp_health.alert_dedup_key(ipsec_health.CHECK, self.res["host_id"], peer)
                peers[key] = item["class"] == snmp_health.DOWN
        return peers

    def port_condition(self, rule: dict, name: str) -> dict | None:
        if name not in self.ports:
            return None
        iface = self.ports[name]
        snapshot = {**_definition(rule), "if_index": iface["if_index"]}
        if rule["metric"] == interface_rules.UTILIZATION_METRIC:
            snapshot["basis"] = _utilization_basis(iface)
        return snapshot

    @cached_property
    def tunnels(self) -> dict[str, str] | None:
        if not self.res.get("vpn_read") or not self.res.get("vpn_details"):
            return None
        snmp = self.res.get("vpn_source") == ipsec_health.SOURCE
        states: dict[str, str] = {}
        for row in self.res["vpn_details"]:
            key = row.get("peer") if snmp else _cli_pair(row)
            if not key or key in states or row.get("status") not in ("up", "down"):
                return None
            states[key] = row["status"]
        if sum(status == "down" for status in states.values()) != self.res["vpn_tunnels_down"]:
            return None
        return states

    @cached_property
    def processors(self) -> list | None:
        oid = self.res.get("cpu_complete_oid")
        rows = self.res.get(cpu_memory.PER_CPU_KEY)
        if not oid or not isinstance(rows, dict) or not rows:
            return None
        if any(not k or type(v) not in (int, float) or not 0 <= v <= 100 for k, v in rows.items()):
            return None
        mean = sum(rows.values()) / len(rows)
        if self.res.get("cpu_percent") not in (mean, round(mean, 1)):
            return None
        return [["cpu", oid, i] for i in sorted(rows)]

    def _members(self, metrics: set[str], *, builtin: bool = False) -> list | None:
        members: list[list] = []
        if "cpu" in metrics:
            if not self.processors:
                return None
            members.extend(self.processors)
        if metrics & {"interface_down", "if_up"}:
            rows = self.res["if_details"]
            if (
                not rows or self.res.get("poll_error") or len(rows) != len(self.ports)
                or sum(i.get("status") == "down" for i in rows) != self.res["if_down_count"]
                or ("if_up" in metrics and sum(i.get("status") == "up" for i in rows) != self.res["if_up_count"])
            ):
                return None
            names = self.counted if builtin else {i["name"] for i in rows if i.get("status") != "admin_down"}
            members.extend(["port", name, self.ports[name]["if_index"]] for name in names)
        if "vpn_down" in metrics:
            if not self.tunnels:
                return None
            members.extend(["peer", key, 0] for key, status in self.tunnels.items() if not builtin or status == "down")
        return sorted(members)

    def builtin_condition(self, check: dict) -> dict | None:
        metric, key = check["metric"], check.get("dedup_key")
        if metric == interface_rules.CRITICAL_DOWN_METRIC and key:
            port = interface_rules.interface_of_alert(key)
            if port and port[1] in self.ports:
                return {"metric": metric, "if_index": self.ports[port[1]]["if_index"]}
        if key:
            if metric == "vpn_down" and self.peers.get(key):
                return {"metric": metric, "peer_key": key, "source": ipsec_health.SOURCE}
            return None
        if metric in self.thresholds:
            snapshot = {"metric": metric, "threshold": self.thresholds[metric]}
            if metric == "cpu":
                snapshot["members"] = self.processors
            return snapshot
        if metric in ("interface_down", "vpn_down"):
            scope = self.down_scope if metric == "interface_down" else self.res.get("vpn_source")
            return {"metric": metric, "scope": scope, "members": self._members({metric}, builtin=True)}
        return None

    def rule_condition(self, rule: dict) -> dict:
        snapshot = _definition(rule)
        if conditions.rule_type(rule) == conditions.RULE_TYPE_NO_DATA:
            return snapshot  # the missing reading has no members or measurement basis
        metrics = {rule["metric"], *conditions.condition_metrics(conditions.rule_conditions(rule))}
        if metrics & {"cpu", "interface_down", "if_up", "vpn_down"}:
            snapshot["members"] = self._members(metrics)
        if "route_count" in metrics:
            snapshot["route_count_measured"] = bool(self.res.get("route_count_measured"))
        if "vpn_down" in metrics:
            snapshot["source"] = self.res.get("vpn_source")
        return snapshot

    def capture_rate(self, rule: dict, hold: PollHold) -> None:
        """Pair only comparable reads, before the rule advances its baseline."""
        metric = rule["metric"]
        members = self._members({metric})
        basis = None
        carried = self.res.get("cli_carried") and (
            metric == "route_count" or (metric == "vpn_down" and self.res.get("vpn_source") != ipsec_health.SOURCE)
        )
        if members is not None and not carried and (metric != "route_count" or self.res.get("route_count_measured")):
            basis = (metric, tuple(map(tuple, members)))
        if basis and hold.previous and hold.baseline_start and hold.baseline_basis == basis:
            self.previous[rule["id"]] = (*hold.previous, hold.baseline_start)
        hold.baseline_basis = basis
        started = _parse_db_time(self.res.get("poll_started_at"))
        read_at = _parse_db_time(self.res.get("read_at"))
        hold.baseline_start = started if started and read_at and started <= read_at else None

    def _port_fault(self, name: str, saved: dict, rule: dict | None, finished: datetime) -> bool | None:
        iface = self.ports.get(name)
        if not iface or saved.get("if_index") != iface["if_index"] or name in self.flapping:
            return None
        metric = saved["metric"]
        critical = self.critical.is_critical(name)
        if metric == interface_rules.CRITICAL_DOWN_METRIC:
            return {"down": True, "up": False}.get(iface.get("status", "")) if critical else None
        if not rule or not interface_rules.rule_selects(
            rule.get("interface_scope") or "all", rule.get("interface_match") or "", name, critical,
        ):
            return None
        index = iface["if_index"]
        if metric != interface_rules.IF_DOWN_METRIC and iface.get("status") != "up":
            return None
        if metric == interface_rules.UTILIZATION_METRIC and (
            not saved.get("basis") or saved["basis"] != _utilization_basis(iface)
        ):
            return None
        if metric in interface_rules.TRAFFIC_METRICS or metric in interface_rules.ERROR_RATE_METRICS:
            key = "traffic_previous" if metric in interface_rules.TRAFFIC_METRICS else "errors_previous"
            prev = self.res.get(key, {}).get(str(index), {})
            start = _parse_db_time(prev.get("polled_at"))
            end = _parse_db_time(self.res.get("read_at"))
            if not start or not end or not finished < start < end or prev.get("if_name") != name:
                return None
        value = interface_rules.interface_reading(metric, iface, (self.res.get("if_rates") or {}).get(index))
        if value is None or value is interface_rules.GONE or not math.isfinite(value):
            return None
        return conditions.check_threshold(value, rule["operator"], float(rule["value"]))

    def _members_fault(self, members: list, *, builtin: bool) -> bool | None:
        down = False
        for kind, name, index in members:
            if kind == "cpu":
                continue  # the entire processor set is checked together
            if kind == "port":
                iface = self.ports.get(name)
                if not iface or iface["if_index"] != index or name in self.flapping:
                    return None
                status = iface.get("status")
                if builtin and status == "down" and name not in self.counted:
                    return None  # no longer counted as a network link
            elif kind == "peer":
                status = (self.tunnels or {}).get(name)
            else:
                return None
            if status not in ("up", "down"):
                return None
            down |= status == "down"
        return down

    def assess(self, source: dict, current: dict, finished: datetime) -> bool | None:
        """Compare the raising definition and the entire occurrence's membership."""
        saved = source.get("condition")
        if not saved or not current or self.res.get("poll_status") != "ok":
            return None
        metric = source["metric"]
        if metric != saved.get("metric"):
            return None
        rule = self.rules.get(source["rule_id"]) if source.get("rule_id") else None
        if source.get("rule_id") and (not rule or any(saved.get(k) != v for k, v in _definition(rule).items())):
            return None
        if source.get("if_name"):
            return self._port_fault(source["if_name"], saved, rule, finished)
        if "peer_key" in saved:
            if self.res.get("vpn_source") == saved["source"]:
                return self.peers.get(saved["peer_key"])
            return None
        no_data = rule is not None and conditions.rule_type(rule) == conditions.RULE_TYPE_NO_DATA
        compound = None if no_data else conditions.rule_conditions(saved)
        metrics = {metric, *conditions.condition_metrics(compound)}
        # Aggregates without identifiable members cannot prove their health.
        if metrics - {"cpu", "memory", "uptime", "route_count", "interface_down", "if_up", "vpn_down"}:
            return None
        if self.res.get("cli_carried") and (
            "route_count" in metrics or ("vpn_down" in metrics and self.res.get("vpn_source") != ipsec_health.SOURCE)
        ):
            return None
        if "route_count" in metrics and not self.res.get("route_count_measured"):
            return None
        values = {m: self.read(self.res, m) for m in metrics}
        if any(v is None or not math.isfinite(v) for v in values.values()):
            return None
        if no_data:
            # Only the absence was alarmed. Require a complete new reading,
            # without comparing it to a sample that never existed.
            return False if self._members(metrics) is not None else None
        if "route_count" in metrics and not saved.get("route_count_measured"):
            return None
        members_down = False
        if metrics & {"cpu", "interface_down", "if_up", "vpn_down"}:
            if not saved.get("members") or not current.get("members") or self._members(metrics, builtin=not rule) is None:
                return None
            if "cpu" in metrics and any(
                [m for m in snapshot["members"] if m[0] == "cpu"] != self.processors for snapshot in (saved, current)
            ):
                return None
            if "vpn_down" in metrics and self.res.get("vpn_source") != saved.get("source", saved.get("scope")):
                return None
            measured = self._members_fault(current["members"], builtin=not rule)
            if measured is None:
                return None
            members_down = measured
        value = values[metric]
        if value is None:
            return None
        if not rule:
            if metric in self.thresholds and self.thresholds[metric] == saved.get("threshold"):
                return value >= saved["threshold"]
            if metric == "interface_down" and self.down_scope == saved.get("scope"):
                return members_down or bool(self.counted)
            if metric == "vpn_down":
                return members_down or value > 0
            return None
        if conditions.rule_type(rule) == conditions.RULE_TYPE_RATE:
            previous = self.previous.get(rule["id"])
            at = _parse_db_time(self.res.get("read_at"))
            if not previous or previous[2] <= finished or not at:
                return None
            rate = conditions.rate_per_minute((previous[0], previous[1]), value, at)
            if rate is None or not math.isfinite(rate):
                return None
            value = rate
        own = conditions.level_for(rule, value) is not None
        if compound and conditions.compound_state(compound, own, values):
            return True
        # An AND expression can stop firing while some parts are still bad.
        if compound and (own or any(
            conditions.check_threshold(values[item["metric"]], item["operator"], float(item["value"]))
            for group in compound["groups"] for item in group["conditions"]
        )):
            return None
        if own:
            return True
        if not conditions.reset_reached(rule, value) or members_down:
            return None
        return False
