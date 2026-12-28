"""Capacity alert rules: warn before an interface fills up.

A rule on one of ``interface_rules.CAPACITY_METRICS`` is judged once per UTC
day from the daily tier of the interface history, after the day before was
rolled up. No device is contacted. The fit and the estimate are the ones of
Monitoring > Capacity with its defaults (``db.interface_utilization_trends``,
``interface_capacity_estimate``: daily 95th percentile, ``HISTORY_DAYS``).

Each interface's daily rows become one reading, which goes through the same
selection, alert cap, suppression and resolve as a per-interface rule at a
poll (``monitoring._evaluate_interface_rule``):

- ``if_utilization_p95``: the 95th percentile of yesterday.
- ``if_days_to_threshold``: the days until the trend reaches the rule's
  ``capacity_threshold_pct`` (0 when it is there). A trend that is flat,
  falling or too far out to date cannot meet the condition.

Too little history (under two days; under ``MIN_ESTIMATE_DAYS`` for the
estimate) or no value for yesterday changes nothing: nothing raised or
resolved. An interface with no history for ``STALE_DAYS`` days, while the
host has some for yesterday, has its alert resolved; a host with none for
yesterday is left as it is. A host that is not in monitoring mode Full has
its capacity alerts resolved, with no recovery notice.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db

from netcontrol import interface_rules, monitoring_mode
from netcontrol.routes import monitoring, state
from netcontrol.routes.metrics_engine import interface_capacity_estimate
from netcontrol.schedule_wake import ScheduleWake, run_on_schedule
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.capacity_alerts")

# The history a trend is fitted over: the Capacity page's default range.
HISTORY_DAYS = 90
# Days of history before an estimate is trusted to alert on.
MIN_ESTIMATE_DAYS = 7
STALE_DAYS = 7
CHECK_SECONDS = 3600
# The loop's heartbeat name (System health), the cross-process claim and the
# stored day of the last complete pass.
LOOP_NAME = "Capacity alerts"
RUN_NAME = "capacity_alerts"
SETTING = "capacity_alerts"
_WAKE = ScheduleWake()
# Who resolved the alert of a host that left monitoring mode Full.
NOT_FULL_RESOLVED_BY = "auto-resolved (not fully monitored)"


def host_readings(
    metric: str, threshold: float, rows: list[dict], now: datetime
) -> tuple[list[dict], dict[int, dict[str, float | None]]] | None:
    """One host's trend rows as the interface table and rates a per-interface
    rule reads (a value of None: not read; a status other than ``up``: the
    condition cannot hold). None when no row has a value for yesterday: the
    host's history says nothing new."""
    today = now.astimezone(UTC).date()
    yesterday = (today - timedelta(days=1)).isoformat()
    oldest = (today - timedelta(days=STALE_DAYS)).isoformat()
    if not any(row["latest_day"] >= yesterday for row in rows):
        return None
    # One row per interface name: after an ifIndex renumber, the newest.
    newest: dict[str, dict] = {}
    for row in sorted(rows, key=lambda r: (r["latest_day"], r["days"])):
        if row.get("if_name") and row["latest_day"] >= oldest:
            newest[str(row["if_name"])] = row
    table: list[dict] = []
    rates: dict[int, dict[str, float | None]] = {}
    # A running number as ifIndex: a reused ifIndex must not mix two names.
    for index, (name, row) in enumerate(sorted(newest.items(), key=lambda item: item[1]["if_index"]), start=1):
        value: float | None = None
        status = "up"
        if row["latest_day"] >= yesterday:
            if metric == interface_rules.UTILIZATION_P95_METRIC:
                value = row["latest"]
            elif row["days"] >= MIN_ESTIMATE_DAYS:
                estimate = interface_capacity_estimate(row, threshold, now)
                if estimate is None or estimate["days_until"] is None:
                    status = "not_filling"
                else:
                    value = float(estimate["days_until"])
        table.append({"name": name, "if_index": index, "status": status})
        rates[index] = {metric: value}
    return table, rates


async def run_pass(now: datetime | None = None) -> dict[str, int]:
    """Judge every enabled capacity rule over the stored history, and resolve
    the capacity alerts of hosts no longer fully monitored. Returns the alerts
    ``raised`` (an open one counted again included) and the hosts that
    ``failed``."""
    now = now or datetime.now(UTC)
    counts = {"raised": 0, "failed": 0}
    # Before the rules and the history: a host can have an open alert and
    # neither any more.
    await _resolve_not_full(counts)
    rules = [
        rule
        for rule in await db.get_alert_rules(enabled_only=True)
        if rule["metric"] in interface_rules.CAPACITY_METRICS
    ]
    if not rules:
        return counts
    start = (now - timedelta(days=HISTORY_DAYS)).strftime("%Y-%m-%d %H:%M:%S+00")
    by_host: dict[int, list[dict]] = {}
    for row in await db.interface_utilization_trends(start, stat="p95"):
        by_host.setdefault(int(row["host_id"]), []).append(row)
    hosts = await db.get_monitoring_mode_hosts(host_ids=by_host)
    suppressions = await db.get_active_alert_suppressions()
    critical = await monitoring.critical_interface_sets()
    for host in hosts:
        host_id = int(host["host_id"])
        if not _fully_monitored(host):
            continue
        try:
            counts["raised"] += await _judge_host(host, by_host[host_id], rules, suppressions, critical, now)
        except Exception as exc:  # noqa: BLE001 - the other hosts are still judged
            counts["failed"] += 1
            LOGGER.warning("capacity alerts: host %s not judged: %s", host_id, type(exc).__name__)
    return counts


def _fully_monitored(host: dict) -> bool:
    """Only a fully monitored host has its interfaces watched."""
    mode, _origin = monitoring_mode.effective_mode(
        host.get("host_monitoring_mode"), host.get("group_monitoring_mode"), host.get("kind_off")
    )
    return mode == monitoring_mode.MODE_FULL


async def _resolve_not_full(counts: dict[str, int]) -> None:
    """Resolve the capacity alerts, acknowledged ones too, of hosts that are
    not fully monitored: nothing else judges them again. No recovery notice."""
    alerts = await db.list_open_monitoring_alerts_by_metric(interface_rules.CAPACITY_METRICS, include_held=True)
    host_ids = {int(a["host_id"]) for a in alerts if a.get("host_id") is not None}
    hosts = await db.get_monitoring_mode_hosts(host_ids=host_ids)
    left = {int(h["host_id"]) for h in hosts if not _fully_monitored(h)}
    failed: set[int] = set()
    for alert in alerts:
        host_id = alert.get("host_id")
        if host_id not in left:
            continue
        try:
            await db.resolve_monitoring_alerts(str(alert["dedup_key"]), NOT_FULL_RESOLVED_BY, notify=False)
        except Exception as exc:  # noqa: BLE001 - the other alerts are still resolved
            failed.add(host_id)
            LOGGER.warning("capacity alerts: host %s not resolved: %s", host_id, type(exc).__name__)
    counts["failed"] += len(failed)


async def _judge_host(
    host: dict,
    rows: list[dict],
    rules: list[dict],
    suppressions: list[dict],
    critical: dict[int, interface_rules.CriticalSet],
    now: datetime,
) -> int:
    host_id = int(host["host_id"])
    group_id = host.get("group_id")
    keys: set[str] | None = None

    async def _suppressed(metric: str) -> bool:
        return monitoring._suppression_active_local(suppressions, host_id, metric, group_id)

    async def _active_keys() -> set[str]:
        nonlocal keys
        if keys is None:
            keys = set(await db.list_open_monitoring_alert_keys(host_id, include_held=True))
        return keys

    raised = 0
    for rule in rules:
        if not monitoring._rule_covers_host(rule, host_id, group_id):
            continue
        threshold = float(rule.get("capacity_threshold_pct") or interface_rules.DEFAULT_CAPACITY_THRESHOLD_PCT)
        readings = host_readings(str(rule["metric"]), threshold, rows, now)
        if readings is None:
            continue
        table, rates = readings
        res: dict[str, Any] = {"host_id": host_id, "poll_status": "ok", "if_details": table, "if_rates": rates}
        raised += await monitoring._evaluate_interface_rule(
            res,
            {**rule, "consecutive": 1},  # one judgement a day, not polls in a row
            None,
            str(host.get("hostname") or ""),
            critical.get(host_id, interface_rules.CriticalSet()),
            _suppressed,
            _active_keys,
        )
    return raised


async def scheduled_pass(now: datetime | None = None) -> dict[str, int] | None:
    """The pass, once per UTC day: after the daily history holds the day
    before, by one app process. A pass cut off by a restart, or with a host
    that failed, is made again at the next check. None when not made."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    today = now.date().isoformat()
    if (await db.get_auth_setting(SETTING) or {}).get("day") == today:
        return None
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    covered_to = (await db.get_interface_tier_coverage("daily"))["covered_to"]
    if covered_to is None or covered_to < midnight:
        return None
    if not await db.claim_scheduled_run(RUN_NAME, CHECK_SECONDS - 60):
        return None
    counts = await run_pass(now)
    if not counts["failed"]:
        await db.set_auth_setting(SETTING, {"day": today})
    LOGGER.info("capacity alerts: %d raised, %d hosts failed", counts["raised"], counts["failed"])
    return counts


async def capacity_alert_loop() -> None:
    """Look every ``CHECK_SECONDS`` whether today's pass is still to be made,
    while monitoring is enabled."""
    await run_on_schedule(
        _WAKE,
        lambda: CHECK_SECONDS,
        lambda: bool(state.MONITORING_CONFIG.get("enabled", True)),
        lambda: scheduled_pass(),
        name=LOOP_NAME,
    )
