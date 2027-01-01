"""Measured values of tracked entities: their history, the built-in alerts
on them and the alert rules that use them.

Run once for each stored collection of a VMware vSphere source, after its
availability was recorded (``record_vsphere_values``, called by
``netcontrol.routes.meraki_topology``), once for each pass over the
reports of the Microsoft Hyper-V servers (``record_hyperv_values``, called
by ``netcontrol.routes.hyperv_monitoring``), and once for each stored
collection of an F5 BIG-IP source (``record_bigip_values``: the health of
the appliance; its values are already stored by the availability tracker,
so this only judges them). Cisco ACI health scores use the same rule
engine after each collection, with no built-in thresholds. The values and the built-in
alert levels come from ``netcontrol.integrations.vsphere.metrics``,
``netcontrol.integrations.hyperv.metrics`` and
``netcontrol.integrations.bigip.metrics`` (one module per source type,
with the same names); this module stores and judges them:

- **History.** Every metric of every host, virtual machine and datastore is
  stored for the collection (``db.record_topology_entity_values``), a value
  that was not read as a gap. Raw rows and daily rollups age out with the
  monitoring and the SLA retention.
- **Built-in alerts** (a datastore filling up, a host or Hyper-V server
  short of CPU or of memory, a machine with an old snapshot): raised on the entity (on its
  inventory host when it is one), raised to critical past the critical
  level, and resolved with a recovery notice by the first collection that
  reads the value back under its level.
- **Alert rules** on these metrics (``alert_rules``): judged per entity
  with the same conditions as at a poll
  (``netcontrol.alert_rule_conditions.step``). A rule applies to an entity
  that is an inventory host when its scope covers that host, and to an
  entity that is none only when the rule has no scope at all. Rules with
  a count or duration keep their progress in ``topology_rule_holds`` so
  the next collection can continue it on any server.

What a collection did not read changes nothing: a value that is ``None``
raises no alert and resolves none (a no-data rule is the one thing that
fires on it), an entity the collection lacks keeps its alerts while the
availability tracker still has it, and a collection that failed stores
nothing, so this never runs for it. An entity a mute or a not monitored
rule covers raises nothing; its open rule alerts are closed here and its
built-in ones with its state alerts (``topology_availability.alert_keys``).
An alert suppression of the metric holds an alert back as for any other.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol import alert_rule_conditions
from netcontrol.integrations.bigip import metrics as bigip_metrics
from netcontrol.integrations.cisco_aci import metrics as aci_metrics
from netcontrol.integrations.hyperv import metrics as hyperv_metrics
from netcontrol.integrations.traffic import store_time
from netcontrol.integrations.vsphere import metrics as vsphere_metrics
from netcontrol.integrations.vsphere.source import INVENTORY_KEY
from netcontrol.routes import state, topology_availability as tracking
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.entity_values")

PROVIDER = vsphere_metrics.PROVIDER
# The values of each source type that has some: its metrics, how its rows
# are built and the built-in alerts on them.
VALUE_SOURCES = {
    vsphere_metrics.PROVIDER: vsphere_metrics,
    hyperv_metrics.PROVIDER: hyperv_metrics,
    bigip_metrics.PROVIDER: bigip_metrics,
    aci_metrics.PROVIDER: aci_metrics,
}
RULE_GONE_BY = db.RULE_REMOVED_RESOLVED_BY
ENTITY_GONE_BY = "auto-resolved"
SOURCE_GONE_BY = "auto-resolved (source deleted)"

# Only rate rules without a hold need a process-local previous reading.
_RuleStates = dict[tuple[str, int], tuple[datetime, alert_rule_conditions.HoldState]]
_RULE_STATES: _RuleStates = {}


def _entity(provider: str, org_ref: int, row: dict[str, Any]) -> dict[str, Any]:
    return {
        "provider": provider,
        "org_ref": int(org_ref),
        "entity_type": row["entity_type"],
        "entity_id": row["entity_id"],
    }


def _rule_applies(rule: dict, host: dict | None) -> bool:
    """Whether ``rule`` takes in an entity: by its host, group, site, tag
    and device type scope when the entity is inventory host ``host``; an
    entity that is no inventory host only when the rule has no scope."""
    if host is None:
        return not rule.get("host_id") and not rule.get("group_id") and rule.get("scope_host_ids") is None
    # Imported here: monitoring imports this module's callers.
    from netcontrol.routes.monitoring import _rule_covers_host

    return _rule_covers_host(rule, int(host["id"]), host.get("group_id"))


async def _raise_built_in(row: dict[str, Any], entity: dict[str, Any], host: dict | None, check: dict) -> None:
    await tracking.deliver_alert(
        host_id=host["id"] if host else None,
        name=row["name"],
        alert_type=tracking.ALERT_TYPE,
        metric=check["metric"],
        message=check["message"],
        severity=check["severity"],
        dedup_key=vsphere_metrics.alert_dedup_key(tracking.dedup_key(entity), check["name"]),
        value=check["value"],
        threshold=check["threshold"],
        cooldown_minutes=state.default_cooldown_minutes(),
        hold_acknowledged=True,
        subject_kind=tracking.ENTITY_SUBJECT_KIND,
        subject_ref=tracking.entity_subject_ref(entity),
        subject_name=row["name"],
        escalate=True,
    )


def _judge_rule(
    rule: dict,
    row: dict[str, Any],
    entity_key: str,
    read_at: datetime,
    holds: _RuleStates,
) -> tuple[alert_rule_conditions.Step, dict | None]:
    """Advance one rule once for this collection, inside the source lock."""
    key = (entity_key, int(rule["id"]))
    waits = int(rule.get("consecutive") or 1) > 1 or int(rule.get("duration_minutes") or 0) > 0
    states = holds if waits else _RULE_STATES
    # Switching the wait on or off must not leave an old rate sample behind.
    other_states = _RULE_STATES if waits else holds
    other_states.pop(key, None)
    saved = states.get(key)
    if saved and read_at <= saved[0]:
        return alert_rule_conditions.Step(), None
    held = saved[1] if saved else alert_rule_conditions.HoldState()
    values = row["values"]
    compound = alert_rule_conditions.rule_conditions(rule)
    # A partial sensor table gives a lower bound. It can prove a high
    # threshold breach, but cannot prove recovery or supply a rate baseline.
    partial = row.get("partial_metrics", ())
    value = values.get(rule["metric"])
    if rule["metric"] in partial and not (
        alert_rule_conditions.rule_type(rule) == alert_rule_conditions.RULE_TYPE_THRESHOLD
        and rule.get("operator") in (">", ">=")
        and alert_rule_conditions.level_for(rule, value) is not None
    ):
        # An unknown primary still lets no-data and compound rules decide.
        value = None
    others = (
        {
            metric: None if metric in partial else values.get(metric)
            for metric in alert_rule_conditions.condition_metrics(compound)
        }
        if compound is not None
        else None
    )
    step = alert_rule_conditions.step(rule, held, value, read_at, others)
    if (waits and held.streak) or held.previous is not None:
        states[key] = (read_at, held)
    else:
        states.pop(key, None)
    return step, others


async def _apply_rule(
    rule: dict,
    row: dict[str, Any],
    entity: dict[str, Any],
    host: dict | None,
    open_keys: set[str],
    covered: bool,
    step: alert_rule_conditions.Step,
    others: dict | None,
) -> tuple[int, int]:
    """Deliver a rule decision after the holds have committed."""
    from netcontrol.routes.monitoring import _rule_alert_message, _rule_threshold

    rule_id = int(rule["id"])
    key = vsphere_metrics.rule_dedup_key(tracking.dedup_key(entity), rule_id)
    resolved = 0
    if step.resolve and key in open_keys:
        resolved = await db.resolve_monitoring_alerts(key)
        open_keys.discard(key)
    if not step.fire or covered or await tracking.alert_suppressed(host, rule["metric"]):
        return 0, resolved
    level = step.level or str(rule.get("severity") or "warning")
    message = f"{row['name']}: {_rule_alert_message(rule, step.value, level, others)}"
    was_open = key in open_keys
    alert_id = await db.create_monitoring_alert(
        host_id=int(host["id"]) if host else None,
        poll_id=None,
        alert_type=alert_rule_conditions.rule_type(rule),
        metric=rule["metric"],
        message=message,
        severity=level,
        value=step.value,
        threshold=_rule_threshold(rule, level),
        rule_id=rule_id,
        dedup_key=key,
        channel_ids=rule.get("channel_ids", "") or "",
        hostname=row["name"],
        cooldown_minutes=max(0, int(rule.get("cooldown_minutes") or 0)),
        hold_acknowledged=True,
        subject_kind=tracking.ENTITY_SUBJECT_KIND,
        subject_ref=tracking.entity_subject_ref(entity),
        subject_name=row["name"],
    )
    open_keys.add(key)
    if was_open and level == alert_rule_conditions.LEVEL_CRITICAL and level != rule.get("severity"):
        current = await db.get_monitoring_alert(alert_id)
        if current is not None and current.get("severity") != level:
            await db.escalate_alert(alert_id, level, message=message, value=step.value)
    return 1, resolved


async def _close_stale_rule_alerts(
    provider: str,
    org_ref: int,
    open_keys: set[str],
    keep: set[str],
    tracked: set[str],
    seen: set[str],
    covered: set[str],
) -> int:
    """Close, with no recovery notice, the open rule alerts of this source
    that no rule stands behind any more: the rule was deleted, disabled,
    moved to another metric or scope, or its entity is muted, not monitored
    or no longer tracked. ``keep``: the keys judged in this pass;
    ``tracked``: the entity keys the availability tracker has; ``seen``:
    those this collection read; ``covered``: those a mute or a not monitored
    rule covers. An entity the tracker still has but this collection lacks
    keeps its alerts."""
    prefix = f"topo:{provider}:{int(org_ref)}:"
    closed = 0
    for key in sorted(open_keys):
        entity_key, marker, _rule = key.rpartition(":rule:")
        if not marker or not key.startswith(prefix) or key in keep:
            continue
        if entity_key not in tracked:
            by = ENTITY_GONE_BY
        elif entity_key in covered:
            by = tracking.MUTED_BY
        elif entity_key in seen:
            by = RULE_GONE_BY
        else:
            continue
        closed += await db.resolve_monitoring_alerts(key, by, notify=False)
    return closed


async def close_source_alerts(org_ref: int, provider: str = PROVIDER) -> int:
    """After a source was deleted: close, with no recovery notice, its open
    built-in and rule alerts on measured values, and forget its rule
    states. Returns how many alerts were closed."""
    prefix = f"topo:{provider}:{int(org_ref)}:"
    async with db.topology_rule_holds(provider, org_ref) as holds:
        holds.clear()
    for state_key in [k for k in _RULE_STATES if k[0].startswith(prefix)]:
        del _RULE_STATES[state_key]
    closed = 0
    for key in sorted(await db.list_open_monitoring_alert_keys(None, include_held=True)):
        if provider == aci_metrics.PROVIDER:
            from netcontrol.routes.topology_sla import entity_ref_of

            if not key.startswith((prefix, f"vendor_alert:{provider}:{org_ref}:")) and not entity_ref_of(key).startswith(
                f"{provider}:{org_ref}:"
            ):
                continue
        elif not key.startswith(prefix) or (":value:" not in key and ":rule:" not in key):
            continue
        closed += await db.resolve_monitoring_alerts(key, SOURCE_GONE_BY, notify=False)
    return closed


async def record_vsphere_values(org_ref: int, snapshot: dict | None, *, now: str | None = None) -> dict[str, int]:
    """Store the values of one stored vSphere collection and raise and
    resolve the alerts on them. Returns ``stored`` (raw rows), ``raised``
    and ``resolved`` (alerts). Never raises."""
    inventory = (snapshot or {}).get(INVENTORY_KEY)
    if not isinstance(inventory, dict):
        return {"stored": 0, "raised": 0, "resolved": 0}
    return await _record(
        PROVIDER, org_ref, lambda read_at: vsphere_metrics.entity_values(inventory, read_at), vsphere_metrics, now
    )


async def record_hyperv_values(org_ref: int, inventory: dict | None, *, now: str | None = None) -> dict[str, int]:
    """Store the values of one pass over the reports of the Hyper-V servers
    (``hyperv.availability.build_inventory``) and raise and resolve the
    alerts on them; as ``record_vsphere_values``. Never raises."""
    if not isinstance(inventory, dict):
        return {"stored": 0, "raised": 0, "resolved": 0}
    return await _record(
        hyperv_metrics.PROVIDER, org_ref, lambda _read_at: hyperv_metrics.entity_values(inventory), hyperv_metrics, now
    )


async def record_bigip_values(org_ref: int, snapshot: dict | None, *, now: str | None = None) -> dict[str, int]:
    """Raise and resolve the alerts on the health values of one stored
    BIG-IP collection (``bigip.metrics.entity_values``: CPU, memory, disks,
    power supplies, fans, temperatures and interfaces of the appliance that
    answered). The availability tracker stored the values with the states
    of the same collection (``EntityState.values``), so ``stored`` is
    always 0 here. Returns ``raised`` and ``resolved`` too. Never raises."""
    return await _record(
        bigip_metrics.PROVIDER, org_ref, lambda _: bigip_metrics.entity_values(snapshot), bigip_metrics, now,
        already_stored=True,
    )


async def record_aci_values(org_ref: int, snapshot: dict, *, now: str) -> dict[str, int]:
    """Judge only scores from the just-recorded APIC observation."""
    return await _record(
        aci_metrics.PROVIDER, org_ref, lambda _: snapshot.get("aci_health") or [], aci_metrics, now,
        already_stored=True,
    )


async def _record(
    provider: str,
    org_ref: int,
    build: Callable[[datetime], list[dict[str, Any]]],
    metrics: Any,
    now: str | None,
    *,
    already_stored: bool = False,
) -> dict[str, int]:
    counts = {"stored": 0, "raised": 0, "resolved": 0}
    try:
        at = str(now or store_time(datetime.now(UTC)))[:19].replace("T", " ")
        read_at = datetime.strptime(at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        rows = build(read_at)
        if not already_stored:
            counts["stored"] = await db.record_topology_entity_values(provider, int(org_ref), rows, now=at)
        elif not rows:
            return counts
    except Exception as exc:  # noqa: BLE001 - the collection is already stored
        LOGGER.warning("entity values: %s source %s not stored: %s", provider, org_ref, type(exc).__name__)
        return counts
    try:
        await _judge(provider, int(org_ref), rows, read_at, counts, metrics)
    except Exception as exc:  # noqa: BLE001 - the next collection judges again
        LOGGER.warning("entity values: %s source %s alerts not judged: %s", provider, org_ref, type(exc).__name__)
    return counts


async def _judge(
    provider: str, org_ref: int, rows: list[dict[str, Any]], read_at: datetime, counts: dict[str, int], metrics: Any
) -> None:
    states = {tracking.dedup_key(row): row for row in await db.list_topology_entity_states(provider, org_ref)}
    index = await tracking._mute_index(provider, org_ref)
    open_keys = set(await db.list_open_monitoring_alert_keys(None, include_held=True))
    keep: set[str] = set()
    seen: set[str] = set()
    muted: set[str] = set()
    targets = []
    for row in rows:
        entity = _entity(provider, org_ref, row)
        entity_key = tracking.dedup_key(entity)
        tracked = states.get(entity_key)
        if tracked is None:
            continue  # the tracker does not follow it: nothing to hang an alert on
        seen.add(entity_key)
        covered = bool(index and index.covered(tracked))
        if covered:
            muted.add(entity_key)
        host = await db.get_host(int(row["host_id"])) if row.get("host_id") else None
        targets.append((row, entity, host, entity_key, covered))
        if metrics is aci_metrics:
            continue  # Only user-defined rules apply to health scores.
        for name in metrics.cleared_alerts(row):
            key = vsphere_metrics.alert_dedup_key(entity_key, name)
            if key in open_keys:
                counts["resolved"] += await db.resolve_monitoring_alerts(key)
                open_keys.discard(key)
        for check in metrics.alert_checks(row):
            if covered or await tracking.alert_suppressed(host, check["metric"]):
                continue
            try:
                await _raise_built_in(row, entity, host, check)
                counts["raised"] += 1
            except Exception as exc:  # noqa: BLE001 - one alert must not stop the others
                LOGGER.warning("entity values: alert for %s failed: %s", entity_key, type(exc).__name__)

    decisions = []
    prefix = f"topo:{provider}:{org_ref}:"
    async with db.topology_rule_holds(provider, org_ref) as holds:
        rules = [rule for rule in await db.get_alert_rules(enabled_only=True) if metrics.is_metric(rule.get("metric"))]
        for row, entity, host, entity_key, covered in targets:
            for rule in rules:
                if rule["metric"] not in row["values"] or not _rule_applies(rule, host):
                    continue
                key = vsphere_metrics.rule_dedup_key(entity_key, int(rule["id"]))
                if not covered:
                    keep.add(key)
                try:
                    step, others = _judge_rule(rule, row, entity_key, read_at, holds)
                    if step.fire or (step.resolve and key in open_keys):
                        decisions.append((rule, row, entity, host, covered, step, others))
                except Exception as exc:  # noqa: BLE001 - one rule must not stop the others
                    LOGGER.warning(
                        "entity values: rule %s on %s failed: %s", rule.get("id"), entity_key, type(exc).__name__
                    )
        # An incomplete collection keeps progress on entities it did not read.
        for cache in (holds, _RULE_STATES):
            for entity_key, rule_id in list(cache):
                if not entity_key.startswith(prefix):
                    continue
                if entity_key not in states or (
                    entity_key in seen and vsphere_metrics.rule_dedup_key(entity_key, rule_id) not in keep
                ):
                    del cache[entity_key, rule_id]
    for rule, row, entity, host, covered, step, others in decisions:
        try:
            raised, resolved = await _apply_rule(rule, row, entity, host, open_keys, covered, step, others)
            counts["raised"] += raised
            counts["resolved"] += resolved
        except Exception as exc:  # noqa: BLE001 - one rule must not stop the others
            LOGGER.warning(
                "entity values: rule %s on %s failed: %s",
                rule.get("id"),
                tracking.dedup_key(entity),
                type(exc).__name__,
            )
    counts["resolved"] += await _close_stale_rule_alerts(provider, org_ref, open_keys, keep, set(states), seen, muted)
