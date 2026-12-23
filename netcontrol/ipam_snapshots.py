"""IPAM utilization snapshots on a schedule, the forecast of a subnet, and
subnet fill alerts.

Schedule (auth setting ``ipam_snapshot``, ``state.IPAM_SNAPSHOT_CONFIG``,
``GET`` / ``PUT /api/ipam/snapshot-config``; docs/ipam.md): while
``enabled``, ``ipam_snapshot_loop`` looks every ``CHECK_SECONDS`` whether a
snapshot is due and, once per ``interval_hours`` across the app processes
that share the database (``db.claim_scheduled_run``, so a restart does not
start the interval again), snapshots every subnet IPAM knows
(``db.capture_subnet_utilization``) and judges the fill alerts. Saving the
setting wakes the loop (``wake_ipam_snapshots``): a new interval applies at
once, counted from the last snapshot.

Fill alerts (alert type and metric ``ipam_subnet_full``, one per subnet and
VRF, dedup key ``ipam_subnet_full:<subnet>@<vrf>``): a subnet whose in-use
percent (``used`` of its usable addresses, as the IPAM subnet list shows
it) is at or above ``warning_pct`` is at warning, at or above
``critical_pct`` critical. With ``forecast_days`` above 0, a subnet the
forecast (``netcontrol.ipam_forecast``, to ``critical_pct``; none before two
weeks of snapshots) says reaches the critical threshold within that many
days is at warning as well. An alert
keeps its level, never lower, until the subnet is ``HYSTERESIS_PCT`` points
below ``warning_pct`` with no forecast due; then it resolves. A warning
that reaches critical is the same alert escalated, and the notification
channels get it as critical. Not judged: subnets with no usable address,
/31 and /32 (IPv6 /127 and /128), and subnets only guessed from host
addresses (``inferred``).

Delivery (``topology_availability.deliver_alert``): a monitoring alert on
the subnet's gateway (the inventory device with an interface address in
it, ``db.list_subnet_gateways``) when it has one, otherwise straight to the
notification channels. Alert suppressions of the metric apply (the
gateway's and its group's, or global ones). The level of each subnet in
alert is kept in ``ipam_subnet_alerts`` between passes. Best effort: an
alert that cannot be delivered is logged and never stops the pass.

After each scheduled pass the addresses two devices answer on are judged for
their own alerts (``netcontrol.ipam_conflict_alerts``).
"""

from __future__ import annotations

import asyncio
import ipaddress
from datetime import datetime, timedelta
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol.dhcp_pools import LEVEL_CRITICAL, LEVEL_OK, LEVEL_RANK, LEVEL_WARNING
from netcontrol.ipam_conflict_alerts import evaluate_conflict_alerts
from netcontrol.ipam_forecast import FORECAST_LOOKBACK_DAYS, Forecast, forecast_to_target, in_use_pct
from netcontrol.schedule_wake import ScheduleWake, run_on_schedule
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.ipam_snapshots")

ALERT_TYPE = "ipam_subnet_full"
METRIC = "ipam_subnet_full"
# An alert resolves only this many points below the warning threshold, so a
# subnet at the edge does not flap.
HYSTERESIS_PCT = 5.0
REASON_THRESHOLD = "threshold"
REASON_FORECAST = "forecast"

# How often the loop looks whether a snapshot is due, and how much earlier
# than a full interval a claim may come (the loop's own timing drifts).
CHECK_SECONDS = 900
CLAIM_SLACK_SECONDS = 60
RUN_NAME = "ipam_snapshot"

# What ``ipam_snapshot_loop`` waits on; a change of the setting wakes it.
SNAPSHOT_WAKE = ScheduleWake()


def wake_ipam_snapshots() -> None:
    """Ask the snapshot loop to look at its setting again now."""
    SNAPSHOT_WAKE.wake()


def interval_seconds(cfg: dict | None = None) -> int:
    """The snapshot interval of the setting, in seconds."""
    cfg = state.IPAM_SNAPSHOT_CONFIG if cfg is None else cfg
    hours = int(cfg.get("interval_hours", state.IPAM_SNAPSHOT_DEFAULTS["interval_hours"]))
    return max(state.IPAM_SNAPSHOT_MIN_HOURS, hours) * 3600


# ── Levels ──────────────────────────────────────────────────────────────────


def alert_key(subnet: str, vrf: str) -> str:
    return f"{ALERT_TYPE}:{subnet}@{vrf}"


def judged(subnet: str, total: int) -> bool:
    """Whether the fill of a subnet is judged: it has usable addresses and
    is shorter than a /31 (IPv6 /127)."""
    try:
        net = ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        return False
    return int(total) > 0 and net.prefixlen < (127 if net.version == 6 else 31)


def forecast_due(forecast: Forecast | None, cfg: dict) -> bool:
    """Whether the forecast reaches the critical threshold within the
    setting's ``forecast_days`` (0: never)."""
    days = int(cfg.get("forecast_days") or 0)
    return days > 0 and forecast is not None and forecast.days_to_target is not None and forecast.days_to_target <= days


def fill_level(pct: float, previous: str | None, cfg: dict, *, due: bool = False) -> str:
    """The level of a subnet at ``pct`` in use, from the level it had:
    ``critical`` at or above ``critical_pct``, ``warning`` at or above
    ``warning_pct`` or with the forecast ``due``. An alert holds its level,
    never lower, until ``pct`` is ``HYSTERESIS_PCT`` points below
    ``warning_pct`` with no forecast due."""
    warning, critical = float(cfg["warning_pct"]), float(cfg["critical_pct"])
    if pct >= critical:
        now = LEVEL_CRITICAL
    elif pct >= warning or due:
        now = LEVEL_WARNING
    else:
        now = LEVEL_OK
    before = previous if previous in LEVEL_RANK else LEVEL_OK
    if before == LEVEL_OK or (now == LEVEL_OK and pct < warning - HYSTERESIS_PCT):
        return now
    return now if LEVEL_RANK[now] > LEVEL_RANK[before] else before


def _days_text(days: float) -> str:
    if days < 1:
        return "within a day"
    rounded = round(days)
    return f"in {rounded} day" + ("" if rounded == 1 else "s")


def alert_message(row: dict, pct: float, level: str, reason: str, days: float | None, cfg: dict) -> str:
    where = row["subnet"] + (f" (VRF {row['vrf_name']})" if row.get("vrf_name") else "")
    used = f"{int(row['used'])} of {int(row['total'])} usable addresses"
    if reason == REASON_FORECAST and days is not None:
        return (
            f"Subnet {where} is {pct:g}% in use ({used}) and is forecast to reach "
            f"{int(cfg['critical_pct'])}% {_days_text(days)}"
        )
    return f"Subnet {where} is {pct:g}% in use: {used}"


# ── Forecasts ───────────────────────────────────────────────────────────────


def forecast_payload(points: list[dict], target_pct: float) -> dict | None:
    """The forecast of one subnet from its snapshot points
    (``db.list_subnet_utilization_points`` rows, oldest first) of the in-use
    percent to ``target_pct``, as the API answers it; ``None`` with too
    little history (``forecast_to_target``). ``days_to_target`` and
    ``projected_at`` count from the newest snapshot (``None``: not filling,
    or at the target, which ``reached`` tells apart)."""
    samples = [(p.get("captured_at"), in_use_pct(p.get("used"), p.get("total"))) for p in points]
    forecast = forecast_to_target(samples, target_pct)
    if forecast is None:
        return None
    last_at, last_pct = samples[-1]
    projected_at = None
    if forecast.days_to_target is not None:
        try:
            newest = datetime.fromisoformat(str(last_at).replace("Z", ""))
        except ValueError:
            newest = None
        if newest is not None:
            projected_at = (newest + timedelta(days=forecast.days_to_target)).isoformat()
    return {
        "basis": "in_use_pct",
        "target_pct": float(target_pct),
        "lookback_days": FORECAST_LOOKBACK_DAYS,
        "points": forecast.points,
        "current_pct": last_pct,
        "slope_pct_per_day": round(forecast.slope_pct_per_day, 4),
        "days_to_target": round(forecast.days_to_target, 1) if forecast.days_to_target is not None else None,
        "projected_at": projected_at,
        "reached": max(last_pct, forecast.newest_pct) >= float(target_pct),
    }


async def subnet_forecast(subnet: str, vrf: str) -> dict | None:
    """The forecast of one subnet in a VRF to the critical threshold of the
    setting (``forecast_payload``)."""
    points = await db.list_subnet_utilization_points(FORECAST_LOOKBACK_DAYS, subnet=subnet, vrf_name=vrf)
    return forecast_payload(points, float(state.IPAM_SNAPSHOT_CONFIG["critical_pct"]))


async def _forecasts(cfg: dict) -> dict[tuple[str, str], Forecast]:
    """The forecast of every subnet with enough history, by (subnet, VRF):
    one read of the window, fitted off the event loop."""
    grouped: dict[tuple[str, str], list[tuple[Any, float]]] = {}
    for point in await db.list_subnet_utilization_points(FORECAST_LOOKBACK_DAYS):
        key = (str(point["subnet"]), str(point.get("vrf_name") or ""))
        grouped.setdefault(key, []).append(
            (point.get("captured_at"), in_use_pct(point.get("used"), point.get("total")))
        )
    target = float(cfg["critical_pct"])

    def fit() -> dict[tuple[str, str], Forecast]:
        fitted = ((key, forecast_to_target(samples, target)) for key, samples in grouped.items())
        return {key: forecast for key, forecast in fitted if forecast is not None}

    return await asyncio.to_thread(fit)


# ── Alerts ──────────────────────────────────────────────────────────────────


async def _resolve(key: str) -> None:
    try:
        await db.resolve_monitoring_alerts(key, "auto-resolved")
    except Exception as exc:  # noqa: BLE001 - best effort
        LOGGER.warning("ipam snapshots: clearing %s failed: %s", key, type(exc).__name__)


async def clear_fill_alerts() -> int:
    """Resolve every open subnet fill alert and forget its level (the
    alerts or the snapshots were turned off). Returns how many there were."""
    stored = await db.list_ipam_subnet_alerts()
    for alert in stored:
        await _resolve(alert_key(alert["subnet"], alert["vrf_name"]))
    await db.save_ipam_subnet_alerts([], [(a["subnet"], a["vrf_name"]) for a in stored])
    return len(stored)


async def evaluate_fill_alerts(rows: list[dict], *, complete: bool = True) -> dict[str, int]:
    """Judge the fill of the subnets just snapshotted (``rows`` of
    ``db.capture_subnet_utilization``): raise, escalate and resolve their
    alerts and store their levels. ``complete``: ``rows`` hold every
    subnet, so an alert of a subnet not among them (gone, or no longer
    judged) resolves. Returns ``raised``, ``escalated``, ``resolved`` and
    ``suppressed`` counts."""
    from netcontrol.routes.topology_availability import alert_suppressed, deliver_alert

    cfg = dict(state.IPAM_SNAPSHOT_CONFIG)
    counts = {"raised": 0, "escalated": 0, "resolved": 0, "suppressed": 0}
    if not cfg.get("alerts_enabled"):
        counts["resolved"] = await clear_fill_alerts()
        return counts
    stored = {(a["subnet"], a["vrf_name"]): a for a in await db.list_ipam_subnet_alerts()}
    forecasts = await _forecasts(cfg) if int(cfg.get("forecast_days") or 0) > 0 else {}
    gateways = await db.list_subnet_gateways()
    cooldown = state.default_cooldown_minutes()
    open_ids: dict[str, int] | None = None
    levels: list[dict] = []
    cleared: list[tuple[str, str]] = []
    judged_keys: set[tuple[str, str]] = set()

    for row in rows:
        key = (str(row["subnet"]), str(row.get("vrf_name") or ""))
        if row.get("inferred") or not judged(key[0], int(row.get("total") or 0)):
            continue
        judged_keys.add(key)
        pct = in_use_pct(row.get("used"), row.get("total"))
        forecast = forecasts.get(key)
        due = forecast_due(forecast, cfg)
        previous = stored.get(key)
        before = previous["level"] if previous else LEVEL_OK
        level = fill_level(pct, before, cfg, due=due)
        dedup = alert_key(*key)
        if level == LEVEL_OK:
            if previous:
                await _resolve(dedup)
                cleared.append(key)
                counts["resolved"] += 1
            continue
        reason = REASON_FORECAST if pct < float(cfg["warning_pct"]) and due else REASON_THRESHOLD
        days = forecast.days_to_target if forecast else None
        levels.append(
            {
                "subnet": key[0],
                "vrf_name": key[1],
                "level": level,
                "reason": reason,
                "in_use_pct": pct,
                "days_to_target": days,
            }
        )
        if level == before:
            continue  # still at its level: the alert raised then stands
        gateway = gateways.get(key)
        if await alert_suppressed(gateway, METRIC):
            counts["suppressed"] += 1
            continue
        host_id = gateway["id"] if gateway else None
        escalating = before == LEVEL_WARNING and level == LEVEL_CRITICAL
        try:
            message = alert_message(row, pct, level, reason, days, cfg)
            if escalating and gateway:
                if open_ids is None:
                    held = await db.list_open_monitoring_alerts_by_metric([METRIC], include_held=True)
                    open_ids = {str(r["dedup_key"]): int(r["id"]) for r in held}
                alert_id = open_ids.get(dedup)
                if alert_id is not None:
                    # The stored alert's severity rises and its escalated
                    # notice goes to the channels (``db.escalate_alert``).
                    await db.escalate_alert(alert_id, LEVEL_CRITICAL, message=message, value=pct)
                    counts["escalated"] += 1
                    continue
            threshold = (
                cfg["critical_pct"] if level == LEVEL_CRITICAL or reason == REASON_FORECAST else cfg["warning_pct"]
            )
            await deliver_alert(
                host_id=host_id,
                name=str((gateway or {}).get("hostname") or key[0]),
                alert_type=ALERT_TYPE,
                metric=METRIC,
                message=message,
                severity=level,
                dedup_key=dedup,
                value=pct,
                threshold=float(threshold),
                cooldown_minutes=cooldown,
                hold_acknowledged=True,
            )
            counts["escalated" if escalating else "raised"] += 1
        except Exception as exc:  # noqa: BLE001 - best effort
            LOGGER.warning("ipam snapshots: alert for %s failed: %s", dedup, type(exc).__name__)

    if complete:
        for key in set(stored) - judged_keys:
            await _resolve(alert_key(*key))
            cleared.append(key)
            counts["resolved"] += 1
    await db.save_ipam_subnet_alerts(levels, cleared)
    return counts


# ── The pass and the loop ───────────────────────────────────────────────────


async def _topology_subnets() -> list[dict] | None:
    """The topology subnet rows the IPAM overview lists (``None``: they
    could not be read)."""
    from netcontrol.routes.meraki_topology import ipam_subnets

    try:
        return await ipam_subnets()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the other subnets are still snapshotted
        LOGGER.warning("ipam snapshots: topology subnets not read: %s", type(exc).__name__)
        return None


async def run_snapshot_pass() -> dict[str, int]:
    """Snapshot every subnet IPAM knows now and judge the fill alerts.
    Returns ``snapshots`` and the alert counts of ``evaluate_fill_alerts``."""
    topology = await _topology_subnets()
    rows = await db.capture_subnet_utilization(topology)
    counts = await evaluate_fill_alerts(rows, complete=topology is not None)
    return {"snapshots": len(rows), **counts}


async def scheduled_pass() -> dict[str, int] | None:
    """The pass when the interval has passed since the last one of any app
    process (``None``: not due)."""
    gap = max(CLAIM_SLACK_SECONDS, interval_seconds() - CLAIM_SLACK_SECONDS)
    if not await db.claim_scheduled_run(RUN_NAME, gap):
        return None
    result = await run_snapshot_pass()
    LOGGER.info(
        "ipam snapshots: %d subnets, alerts raised %d, escalated %d, resolved %d",
        result["snapshots"],
        result["raised"],
        result["escalated"],
        result["resolved"],
    )
    try:
        conflicts = await evaluate_conflict_alerts()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - judged again after the next pass
        LOGGER.warning("ipam snapshots: address conflicts not judged: %s", type(exc).__name__)
    else:
        LOGGER.info(
            "ipam snapshots: %d address conflicts, alerts raised %d, resolved %d",
            conflicts["conflicts"],
            conflicts["raised"],
            conflicts["resolved"],
        )
    return result


async def ipam_snapshot_loop() -> None:
    """Snapshot every subnet once per ``interval_hours`` of the setting
    while it is enabled (``scheduled_pass``, looked at every
    ``CHECK_SECONDS`` and at once when the setting changes)."""
    await run_on_schedule(
        SNAPSHOT_WAKE,
        lambda: CHECK_SECONDS,
        lambda: bool(state.IPAM_SNAPSHOT_CONFIG.get("enabled")),
        lambda: scheduled_pass(),
        name=LOOP_NAME,
        pass_on_wake=True,
    )


# The loop's heartbeat name (System health, ``poller_health``).
LOOP_NAME = "IPAM snapshots"
