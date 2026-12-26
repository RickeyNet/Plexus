---
name: add-monitoring-metric-or-alert
description: Use when adding a Plexus monitored metric (a value read during a poll, SNMP or CLI health check, time series) or a new alert type, or changing SLA or availability evaluation.
---

# Add a monitored metric or an alert type

## Inputs

- `agent-index/backend/monitoring.md`: "Data flow", "Retention: raw vs rollups",
  "Reuse, don't rewrite", "Gotchas" (`python tools/outline.py <file>`).
- SLA and availability: [SLA workflows](../../../agent-index/backend/monitoring.md#inventory-and-topology-sla-workflows) and the Vendor Monitoring Parity Standard in `AGENTS.md`.
- Code: `netcontrol/routes/monitoring.py` and `netcontrol/routes/metrics_engine.py`
  (outline both), `netcontrol/remote_poller_protocol.py`.
- Folder rules: `netcontrol/routes/CLAUDE.md`, `tests/CLAUDE.md`,
  `netcontrol/static/frontend/CLAUDE.md`.

## A metric

1. Read it in the poll: SNMP/CLI in `_poll_host_monitoring` or a health module
   (state checks: add a `snmp_health.HealthCheck` to the module's `CHECKS`, which
   joins `health_checks.CHECKS`); put it under a key of the poll result `res`.
2. Remote pollers: a new result key must be in
   `remote_poller_protocol.extra_result_keys()` (or `_CORE_KEYS`), or the central
   server silently drops it.
3. Time series: add rows in `metrics_engine.emit_metric_samples_from_poll`
   (`(host_id, name, labels_json, value)`) and the name to `_DOWNSAMPLE_METRICS`
   there, or history ends at 48 hours. New `monitoring_polls` columns need a
   migration (the `add-db-table-or-query` skill).
4. Alert rules: return it from `_metric_value_from_poll` (delegate to the
   module's `metric_value`/`METRICS`); `_metric_read_from_poll` returns `None`
   when 0 means "not read" (rules fire on it); a new `METRICS` set goes in
   `_is_rule_metric`. Add it to the frontend rule metric lists
   (`src/pages/Monitoring/RulesTab.tsx`, `SuppressionsTab.tsx`).
5. Tests: `tests/test_monitoring*.py` and the health module's tests (grep
   `agent-index/generated/test-files/`; missing? `python tools/build_agent_index.py`).

## An alert type

1. Build a check dict `{metric, alert_type, message, severity, value, threshold,
   dedup_key}`; per-item dedup keys look like `{host_id}:<metric>:<instance>`.
   Put the logic in a domain module with `alert_checks(...)` and
   `cleared_keys(...)` (pattern: `qos_health`, `dhcp_pools`, `wireless_health`).
2. Wire it in `_evaluate_alerts_for_poll`: extend `built_in_checks`; resolve
   cleared keys with `db.resolve_monitoring_alerts(key)` only when the poll
   actually read the data.
3. Non-poll sources call `db.create_monitoring_alert(...)` directly
   (`hold_acknowledged=True` plus `cooldown_minutes` for state alerts;
   `notify=False` to record without notifying). Alerts without an inventory
   host use `topology_availability.deliver_alert`.
4. Honour suppressions (`_suppression_active_local` / `db.is_alert_suppressed`)
   for the metric name.
5. Update `docs/monitoring.md`, and the coverage matrix if it is per vendor.

Finish: `python tools/verify.py`.
