"""
baseline_alerting.py -- Statistical baseline deviation alerting

Provides:
  - Baseline computation from the hourly metric rollups (and the raw
    samples of the hours not rolled up yet)
  - Deviation detection using z-score against time-of-day baselines
  - Baseline alert rule CRUD API endpoints
  - Integration with the monitoring poll loop for live deviation checks
  - Background loop for periodic baseline recomputation

Object scope: a baseline rule follows the host or inventory group it
targets (a global rule is read by everyone, changed only by unrestricted
callers; ``netcontrol.routes.monitoring.MONITORING_RULE``); baselines
follow their host.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

import netcontrol.routes.state as state
from netcontrol.object_scope import (
    HOST_NOT_FOUND,
    filter_rows,
    require_new_row,
    require_object_host,
    require_row,
    scoped,
)
from netcontrol.routes.metrics_engine import CUSTOM_METRIC_PREFIX
from netcontrol.routes.monitoring import MONITORING_RULE, require_rule_change, suppression_active
from netcontrol.routes.shared import _session_user
from netcontrol.sample_history import history_complete
from netcontrol.telemetry import configure_logging

router = APIRouter()
LOGGER = configure_logging("plexus.baseline_alerting")


# ═════════════════════════════════════════════════════════════════════════════
# Pydantic Models
# ═════════════════════════════════════════════════════════════════════════════


# The severities a baseline rule may raise.
_SEVERITY = r"^(info|warning|critical)$"


class BaselineAlertRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=500)
    metric_name: str = Field(min_length=1, max_length=100)
    host_id: int | None = None
    group_id: int | None = None
    sensitivity: float = Field(2.0, gt=0, le=10)
    min_samples: int = Field(100, ge=1, le=100_000)
    learning_days: int = Field(14, ge=1, le=90)
    enabled: bool = True
    severity: str = Field("warning", pattern=_SEVERITY)
    cooldown_minutes: int = Field(30, ge=0, le=10_080)


class BaselineAlertRuleUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=500)
    metric_name: str | None = Field(None, min_length=1, max_length=100)
    host_id: int | None = None
    group_id: int | None = None
    sensitivity: float | None = Field(None, gt=0, le=10)
    min_samples: int | None = Field(None, ge=1, le=100_000)
    learning_days: int | None = Field(None, ge=1, le=90)
    enabled: bool | None = None
    severity: str | None = Field(None, pattern=_SEVERITY)
    cooldown_minutes: int | None = Field(None, ge=0, le=10_080)


# The fields an update may set to null: the scope (null host and group: every device).
_NULLABLE_UPDATES = ("host_id", "group_id")

# The fields that decide which devices and metric a rule covers.
_COVERAGE_FIELDS = frozenset({"enabled", "metric_name", "host_id", "group_id"})


# ═════════════════════════════════════════════════════════════════════════════
# Baseline Computation
# ═════════════════════════════════════════════════════════════════════════════


# z for the 95th percentile of a normal distribution: the spread of an hour
# rolled up before migration 0194 (no ``val_stddev``) is read from its p95.
_P95_Z = 1.645


def _finite(value) -> float | None:
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    return None if math.isnan(number) or math.isinf(number) else number


def _pool_hours(hours: list[dict]) -> dict:
    """Pool hour summaries (``get_metric_hours`` rows) into one baseline:
    the mean weighted by sample count, and the population standard
    deviation of all their samples (each hour's own spread plus its mean's
    distance from the pooled mean). ``p95`` is the 95th percentile, by
    sample count, of the hours' 95th percentiles."""
    parts = []
    for hour in hours:
        n, avg = _finite(hour.get("sample_count")), _finite(hour.get("val_avg"))
        if not n or n <= 0 or avg is None:
            continue
        p95 = _finite(hour.get("val_p95"))
        stddev = _finite(hour.get("val_stddev"))
        if stddev is None:
            stddev = max(0.0, ((p95 if p95 is not None else avg) - avg) / _P95_Z)
        low, high = _finite(hour.get("val_min")), _finite(hour.get("val_max"))
        parts.append(
            (n, avg, stddev, avg if low is None else low, avg if high is None else high, avg if p95 is None else p95)
        )
    if not parts:
        return {"avg": 0.0, "stddev": 0.0, "min": 0.0, "max": 0.0, "p95": 0.0, "count": 0}

    total = sum(p[0] for p in parts)
    avg = sum(p[0] * p[1] for p in parts) / total
    variance = sum(p[0] * (p[2] ** 2 + (p[1] - avg) ** 2) for p in parts) / total
    seen = 0.0
    p95 = parts[-1][5]
    for n, _avg, _sd, _low, _high, hour_p95 in sorted(parts, key=lambda p: p[5]):
        seen += n
        if seen >= 0.95 * total:
            p95 = hour_p95
            break
    return {
        "avg": round(avg, 4),
        "stddev": round(math.sqrt(max(variance, 0.0)), 4),
        "min": round(min(p[3] for p in parts), 4),
        "max": round(max(p[4] for p in parts), 4),
        "p95": round(p95, 4),
        "count": int(total),
    }


async def compute_baselines_for_host(host_id: int, metric_name: str, learning_days: int = 14) -> int:
    """Compute baselines for a host/metric, grouped by day-of-week and hour-of-day.

    Learns from the hourly rollups of the past ``learning_days`` (kept 30
    days, so a longer window learns from the 30 days there are), and from
    the raw samples of an hour no rollup covers yet: raw samples are kept
    48 hours only. Each (day_of_week, hour_of_day) bucket and each any-day
    hour (day_of_week -1) pools its hours (``_pool_hours``); its
    ``sample_count`` is the number of samples behind it.

    Returns number of baseline entries created/updated; 0, writing
    nothing, while the window still has history from before migration 0144
    to move in (the next cycle computes it).
    """
    since = datetime.now(UTC) - timedelta(days=learning_days)
    if not await history_complete("metric_samples", since.isoformat()):
        LOGGER.info("baseline: host=%d metric=%s deferred until the sample history move finishes", host_id, metric_name)
        return 0
    hours = await db.get_metric_hours(host_id, metric_name, since)
    if not hours:
        return 0

    # Group by (day_of_week, hour_of_day), and by hour for the any-day baseline.
    buckets: dict[tuple[int, int], list[dict]] = {}
    for hour in hours:
        try:
            ts = datetime.fromisoformat(str(hour["period_start"]))
        except TypeError, ValueError:
            continue
        buckets.setdefault((ts.weekday(), ts.hour), []).append(hour)
        buckets.setdefault((-1, ts.hour), []).append(hour)

    updated = 0
    for (dow, hod), rows in buckets.items():
        stats = _pool_hours(rows)
        if stats["count"] < 3:
            continue
        await db.upsert_metric_baseline(
            host_id=host_id,
            metric_name=metric_name,
            day_of_week=dow,
            hour_of_day=hod,
            baseline_avg=stats["avg"],
            baseline_stddev=stats["stddev"],
            baseline_min=stats["min"],
            baseline_max=stats["max"],
            baseline_p95=stats["p95"],
            sample_count=stats["count"],
            learning_window_days=learning_days,
        )
        updated += 1

    LOGGER.info(
        "baseline: computed %d entries for host=%d metric=%s (window=%dd)", updated, host_id, metric_name, learning_days
    )
    return updated


# ═════════════════════════════════════════════════════════════════════════════
# Deviation Detection
# ═════════════════════════════════════════════════════════════════════════════


# What a reading is against its baseline (``baseline_reading``).
NO_BASELINE = "no_baseline"
IN_BAND = "in_band"
DEVIATION = "deviation"

# Who resolved a baseline deviation alert whose value is back in its band.
BACK_IN_BAND_RESOLVED_BY = "auto-resolved (back in band)"


# The fewest samples a baseline is read with when the caller names no rule
# (a rule's ``min_samples``).
DEFAULT_MIN_SAMPLES = 10


async def baseline_reading(
    host_id: int,
    metric_name: str,
    current_value: float,
    sensitivity: float = 2.0,
    min_samples: int = DEFAULT_MIN_SAMPLES,
) -> dict:
    """Compare current_value with the baseline of this hour.

    Uses the specific (day_of_week, hour) baseline first, falls back to the
    any-day (day_of_week=-1) baseline; each counts only with at least
    ``min_samples`` samples behind it. Returns ``{"state": ...}``:
    ``no_baseline`` (too few samples, or no variance: nothing can be
    said, so an open alert stays), ``in_band`` (within ``sensitivity``
    standard deviations: an open alert resolves) or ``deviation``, with the
    deviation facts (``check_baseline_deviation``).
    """
    now = datetime.now(UTC)
    dow = now.weekday()
    hod = now.hour

    # Try specific day+hour baseline first
    floor = max(1, int(min_samples or 0))
    baseline = await db.get_metric_baseline(host_id, metric_name, dow, hod)
    if not baseline or (baseline.get("sample_count") or 0) < floor:
        # Fall back to any-day baseline
        baseline = await db.get_metric_baseline(host_id, metric_name, -1, hod)

    if not baseline or (baseline.get("sample_count") or 0) < floor:
        return {"state": NO_BASELINE}

    avg = baseline["baseline_avg"]
    stddev = baseline["baseline_stddev"]

    if stddev <= 0:
        # No variance - can't compute z-score
        return {"state": NO_BASELINE}

    z_score = (current_value - avg) / stddev

    if abs(z_score) <= sensitivity:
        return {"state": IN_BAND}

    direction = "above" if z_score > 0 else "below"
    return {
        "state": DEVIATION,
        "host_id": host_id,
        "metric_name": metric_name,
        "current_value": round(current_value, 2),
        "baseline_avg": round(avg, 2),
        "baseline_stddev": round(stddev, 2),
        "z_score": round(z_score, 2),
        "sensitivity": sensitivity,
        "direction": direction,
        "deviation_pct": round(abs(current_value - avg) / avg * 100, 1) if avg != 0 else 0,
        "message": (
            f"{metric_name} at {round(current_value, 1)} is {round(abs(z_score), 1)} "
            f"sigma {direction} baseline of {round(avg, 1)} ± {round(stddev, 1)}"
        ),
    }


async def check_baseline_deviation(
    host_id: int, metric_name: str, current_value: float, sensitivity: float = 2.0
) -> dict | None:
    """The deviation facts when current_value deviates from its baseline,
    else None (in band, or no baseline: ``baseline_reading`` tells which)."""
    reading = await baseline_reading(host_id, metric_name, current_value, sensitivity)
    if reading["state"] != DEVIATION:
        return None
    return {k: v for k, v in reading.items() if k != "state"}


def baseline_alert_key(host_id: int, metric_name: str) -> str:
    """The dedup key of the baseline deviation alert of one host and metric."""
    return f"{host_id}:baseline:{metric_name}"


async def evaluate_baseline_alerts_for_poll(
    poll_result: dict,
    poll_id: int,
    host: dict | None = None,
    suppressions: list[dict] | None = None,
) -> int:
    """Evaluate all enabled baseline alert rules against a poll result.

    Called from the monitoring poll loop after threshold checks, with the
    polled ``host`` row (its group and hostname; read here once when not
    given or it has no ``group_id``) and the cycle's active ``suppressions`` (None: asked of the
    database). A host, group or global suppression of the alert's metric
    (``baseline_<metric>``) holds it back; the alert names the host. A
    reading against a baseline with fewer than the rule's ``min_samples``
    samples raises and resolves nothing. A value
    out of its band raises (or counts on) the rule's alert; within the
    rule's ``cooldown_minutes`` of being resolved the same alert opens
    again, and an operator's acknowledgement holds until the value is back.
    A value back in its band resolves the alert; with no baseline for the
    hour nothing changes. A rule turned off, deleted or moved while this poll
    ran does not leave the alert it just raised open.
    Returns number of deviations alerted.
    """
    host_id = poll_result["host_id"]
    rules = await db.list_baseline_alert_rules(enabled_only=True)
    if not rules:
        return 0
    if host is None or "group_id" not in host:
        host = await db.get_host(host_id) or host or {}
    group_id = host.get("group_id")
    hostname = str(host.get("hostname") or "")

    alerts_created = 0
    raised: set[str] = set()
    open_keys: set[str] | None = None
    for rule in rules:
        # Check if rule applies to this host
        rule_host_id = rule.get("host_id")
        rule_group_id = rule.get("group_id")
        if rule_host_id and rule_host_id != host_id:
            continue
        if rule_group_id and group_id != rule_group_id:
            continue

        metric_name = rule["metric_name"]
        sensitivity = rule.get("sensitivity", 2.0)

        # Get the current value from poll results (a custom OID metric's
        # from its custom_metrics: netcontrol/custom_oids.py)
        current_value = poll_result.get(metric_name)
        if current_value is None and metric_name.startswith(CUSTOM_METRIC_PREFIX):
            current_value = (poll_result.get("custom_metrics") or {}).get(metric_name)
        if current_value is None:
            continue

        try:
            current_value = float(current_value)
        except ValueError, TypeError:
            continue

        reading = await baseline_reading(
            host_id, metric_name, current_value, sensitivity, rule.get("min_samples") or DEFAULT_MIN_SAMPLES
        )
        dedup_key = baseline_alert_key(host_id, metric_name)
        if reading["state"] == IN_BAND:
            # Back in its band: the alert of this host and metric resolves.
            # The open keys are read once per poll, and only when needed.
            if open_keys is None:
                open_keys = set(
                    await db.list_open_monitoring_alert_keys(
                        host_id, alert_type="baseline_deviation", include_held=True
                    )
                )
            if dedup_key in open_keys:
                await db.resolve_monitoring_alerts(dedup_key, BACK_IN_BAND_RESOLVED_BY)
                open_keys.discard(dedup_key)
            continue
        if reading["state"] != DEVIATION:
            continue

        metric = f"baseline_{metric_name}"
        if suppressions is not None:
            suppressed = suppression_active(suppressions, host_id, metric, group_id)
        else:
            suppressed = await db.is_alert_suppressed(host_id, metric, group_id)
        if suppressed:
            continue

        await db.create_monitoring_alert(
            host_id=host_id,
            poll_id=poll_id,
            alert_type="baseline_deviation",
            metric=metric,
            message=reading["message"],
            severity=rule.get("severity", "warning"),
            value=current_value,
            dedup_key=dedup_key,
            hostname=hostname,
            cooldown_minutes=max(0, int(rule.get("cooldown_minutes") or 0)),
            hold_acknowledged=True,
        )
        alerts_created += 1
        raised.add(metric_name)

    if raised:
        # Read again: a rule changed since the read above closed only the
        # alerts that were open then (``close_uncovered_alerts``).
        current = await db.list_baseline_alert_rules(enabled_only=True)
        for metric_name in raised:
            if covering_rule(current, {"id": host_id, "group_id": group_id}, metric_name) is None:
                await db.resolve_monitoring_alerts(
                    baseline_alert_key(host_id, metric_name), db.RULE_REMOVED_RESOLVED_BY, notify=False
                )

    return alerts_created


async def close_uncovered_alerts(metric_name: str) -> int:
    """Resolve the open and held deviation alerts of ``metric_name`` on the
    devices no enabled baseline rule on it covers: no poll would evaluate them
    again (not a recovery: no notice). Returns how many were open."""
    metric = f"baseline_{metric_name}"
    alerts = await db.list_open_monitoring_alerts_by_metric([metric], include_held=True)
    if not alerts:
        return 0
    rules = await db.list_baseline_alert_rules(enabled_only=True)
    uncovered = []
    for host_id in {a["host_id"] for a in alerts}:
        host = await db.get_host(host_id) or {"id": host_id}
        if covering_rule(rules, host, metric_name) is None:
            uncovered.append(host_id)
    return await db.resolve_alerts_of_metric(
        "baseline_deviation", metric, db.RULE_REMOVED_RESOLVED_BY, host_ids=uncovered
    )


async def close_orphaned_alerts() -> int:
    """``close_uncovered_alerts`` for every metric with an open or held
    deviation alert. Run at app start: a rule turned off or deleted before
    rule changes closed their alerts left them open. Returns how many were
    open."""
    keys = await db.list_open_monitoring_alert_keys(None, alert_type="baseline_deviation", include_held=True)
    metrics = {key.partition(":baseline:")[2] for key in keys} - {""}
    closed = 0
    for metric_name in sorted(metrics):
        closed += await close_uncovered_alerts(metric_name)
    return closed


# ═════════════════════════════════════════════════════════════════════════════
# Background Baseline Computation Loop
# ═════════════════════════════════════════════════════════════════════════════


async def run_baseline_computation_cycle():
    """Recompute baselines for all metrics referenced by active baseline alert rules."""
    rules = await db.list_baseline_alert_rules(enabled_only=True)
    if not rules:
        return

    # Collect unique (host_id | group, metric) pairs
    tasks_to_compute: list[tuple[int, str, int]] = []

    for rule in rules:
        metric = rule["metric_name"]
        learning_days = rule.get("learning_days", 14)

        if rule.get("host_id"):
            tasks_to_compute.append((rule["host_id"], metric, learning_days))
        elif rule.get("group_id"):
            hosts = await db.get_hosts_for_group(rule["group_id"])
            for h in hosts:
                tasks_to_compute.append((h["id"], metric, learning_days))
        else:
            # Global rule - compute for all hosts
            groups = await db.get_all_groups()
            for g in groups:
                hosts = await db.get_hosts_for_group(g["id"])
                for h in hosts:
                    tasks_to_compute.append((h["id"], metric, learning_days))

    # Deduplicate
    seen = set()
    unique_tasks = []
    for t in tasks_to_compute:
        key = (t[0], t[1])
        if key not in seen:
            seen.add(key)
            unique_tasks.append(t)

    total = 0
    for host_id, metric, days in unique_tasks:
        try:
            count = await compute_baselines_for_host(host_id, metric, days)
            total += count
        except Exception as exc:
            LOGGER.debug("baseline: computation error for host=%d metric=%s: %s", host_id, metric, str(exc))

    if total > 0:
        LOGGER.info("baseline: recomputed %d baseline entries across %d host-metric pairs", total, len(unique_tasks))


# ═════════════════════════════════════════════════════════════════════════════
# API Endpoints
# ═════════════════════════════════════════════════════════════════════════════


_RULE_NOT_FOUND = "Baseline alert rule not found"


@router.get("/api/baseline-rules")
@scoped("list")
async def list_rules(request: Request, enabled_only: bool = Query(False)):
    return await filter_rows(MONITORING_RULE.name, await db.list_baseline_alert_rules(enabled_only), request)


@router.get("/api/baseline-rules/{rule_id}")
@scoped("rule")
async def get_rule(rule_id: int, request: Request):
    return await require_row(
        request, MONITORING_RULE.name, await db.get_baseline_alert_rule(rule_id), not_found=_RULE_NOT_FOUND
    )


@router.post("/api/baseline-rules", status_code=201)
@scoped("create")
async def create_rule(body: BaselineAlertRuleCreate, request: Request):
    await require_new_row(request, MONITORING_RULE.name, {"host_id": body.host_id, "group_id": body.group_id})
    username = _session_user(request)
    rule_id = await db.create_baseline_alert_rule(
        **body.model_dump(),
        created_by=username,
    )
    return {"id": rule_id}


@router.put("/api/baseline-rules/{rule_id}")
@scoped("rule")
async def update_rule(rule_id: int, body: BaselineAlertRuleUpdate, request: Request):
    updates = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k in _NULLABLE_UPDATES}
    rule = await require_rule_change(
        request, await db.get_baseline_alert_rule(rule_id), updates, not_found=_RULE_NOT_FOUND
    )
    if updates:
        await db.update_baseline_alert_rule(rule_id, **updates)
    if updates.keys() & _COVERAGE_FIELDS:
        await close_uncovered_alerts(rule["metric_name"])
    return await db.get_baseline_alert_rule(rule_id)


@router.delete("/api/baseline-rules/{rule_id}")
@scoped("rule")
async def delete_rule(rule_id: int, request: Request):
    rule = await require_rule_change(request, await db.get_baseline_alert_rule(rule_id), {}, not_found=_RULE_NOT_FOUND)
    # Turned off first: a delete cut short leaves a rule that can be deleted again.
    await db.update_baseline_alert_rule(rule_id, enabled=0)
    await close_uncovered_alerts(rule["metric_name"])
    await db.delete_baseline_alert_rule(rule_id)
    return {"deleted": True}


@router.get("/api/baselines")
@scoped("host")
async def get_baselines(
    request: Request,
    host_id: int = Query(...),
    metric: str | None = Query(None),
):
    """View computed baselines for a host."""
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    return await db.get_baselines_for_host(host_id, metric)


@router.post("/api/baselines/compute")
@scoped("host")
async def trigger_compute(
    request: Request,
    host_id: int = Query(...),
    metric: str = Query(...),
    learning_days: int = Query(14, ge=1, le=90),
):
    """Trigger immediate baseline recomputation for a host/metric."""
    await require_object_host(request, host_id, write=True, not_found=HOST_NOT_FOUND)
    count = await compute_baselines_for_host(host_id, metric, learning_days)
    return {"baselines_computed": count, "host_id": host_id, "metric": metric}


def covering_rule(rules: list[dict], host: dict, metric_name: str) -> dict | None:
    """The enabled rule on ``metric_name`` that covers ``host`` (its ``id``
    and ``group_id``), most specific first: the host's own rule, then its
    group's, then a global one; the lowest id among equals. None when no
    rule covers it."""
    best: tuple[int, int] | None = None
    found = None
    for rule in rules:
        if not rule.get("enabled", True) or rule.get("metric_name") != metric_name:
            continue
        if rule.get("host_id"):
            if rule["host_id"] != host.get("id"):
                continue
            rank = 0
        elif rule.get("group_id"):
            if rule["group_id"] != host.get("group_id"):
                continue
            rank = 1
        else:
            rank = 2
        key = (rank, int(rule.get("id") or 0))
        if best is None or key < best:
            best, found = key, rule
    return found


def _band(entry: dict, sensitivity: float) -> dict:
    """One learned baseline's normal band: ``sensitivity`` standard
    deviations either side of its mean (the lower edge not below 0)."""
    avg = float(entry["baseline_avg"])
    stddev = float(entry["baseline_stddev"] or 0)
    return {
        "avg": round(avg, 4),
        "stddev": round(stddev, 4),
        "lower": round(max(0.0, avg - sensitivity * stddev), 4),
        "upper": round(avg + sensitivity * stddev, 4),
        "sample_count": int(entry.get("sample_count") or 0),
    }


def baseline_bands(baselines: list[dict], sensitivity: float, min_samples: int) -> list[dict | None]:
    """The band a reading is held to at each hour of the week, as
    ``baseline_reading`` picks it: 168 entries, index ``day_of_week * 24 +
    hour`` (UTC, Monday 0), each the day's own baseline when it has
    ``min_samples`` samples, else the any-day one of that hour, else None
    (no baseline, or no spread: nothing is said of a reading then).
    ``any_day`` tells which was used."""
    floor = max(1, int(min_samples or 0))
    usable = {
        (b["day_of_week"], b["hour_of_day"]): b
        for b in baselines
        if (b.get("sample_count") or 0) >= floor and (b.get("baseline_stddev") or 0) > 0
    }
    out: list[dict | None] = []
    for dow in range(7):
        for hour in range(24):
            entry = usable.get((dow, hour))
            any_day = entry is None
            if entry is None:
                entry = usable.get((-1, hour))
            out.append(None if entry is None else {**_band(entry, sensitivity), "any_day": any_day})
    return out


@router.get("/api/baselines/{host_id}/{metric}/chart")
@scoped("host")
async def get_baseline_chart_data(request: Request, host_id: int, metric: str):
    """The learned normal band of one host's metric, for drawing on its chart.

    The band is the one the deviation alert holds a reading to: the
    sensitivity and minimum samples of the enabled rule covering the host
    and metric (``covering_rule``; 2 standard deviations and 10 samples with
    no rule). ``bands`` has one entry per hour of the week
    (``baseline_bands``), ``hours`` the 24 any-day baselines.
    """
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    host = await db.get_host(host_id) or {"id": host_id}
    rule = covering_rule(await db.list_baseline_alert_rules(enabled_only=True), host, metric)
    sensitivity = float(rule.get("sensitivity") or 2.0) if rule else 2.0
    min_samples = int(rule.get("min_samples") or DEFAULT_MIN_SAMPLES) if rule else DEFAULT_MIN_SAMPLES
    baselines = await db.get_baselines_for_host(host_id, metric)

    hourly = {b["hour_of_day"]: b for b in baselines if b.get("day_of_week") == -1}
    hours = []
    for hour in range(24):
        entry = hourly.get(hour)
        hours.append(
            {
                "hour": hour,
                **(
                    _band(entry, sensitivity)
                    if entry
                    else {"avg": None, "stddev": None, "lower": None, "upper": None, "sample_count": 0}
                ),
            }
        )

    return {
        "host_id": host_id,
        "metric": metric,
        "sensitivity": sensitivity,
        "min_samples": min_samples,
        "rule": {"id": rule["id"], "name": rule.get("name") or ""} if rule else None,
        "hours": hours,
        "bands": baseline_bands(baselines, sensitivity, min_samples),
    }
