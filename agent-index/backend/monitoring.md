# Monitoring, alerting and notification

Read this when you touch the inventory poll, SNMP/ICMP/SSH health reads, alert
rules/suppressions, SLA targets and rollups, SNMP traps, syslog rules, the flow
collector, notification channels/webhooks/SIEM, remote pollers or retention.
For SLA or availability changes, start with the [inventory and topology SLA workflows](#inventory-and-topology-sla-workflows).
For vendor collection setup, see [integrations.md](integrations.md). Route list and gates:
[../generated/api-routes/](../generated/api-routes/README.md); tables:
[../generated/db-tables.md](../generated/db-tables.md).

## Key files

| Concern | File / symbol |
|---|---|
| Poll loop, alert evaluation, SLA, availability, monitoring API (4k lines) | `netcontrol/routes/monitoring.py`: `_monitoring_poll_loop`, `_run_monitoring_poll_once`, `_poll_host_monitoring`, `_process_poll_result`, `_evaluate_alerts_for_poll`, `_evaluate_host_reachability`, `run_sla_cycle`, `evaluate_sla_targets`, `_run_retention_cleanup_throttled` |
| Monitoring settings + defaults | `netcontrol/routes/state.py` (`MONITORING_DEFAULTS`, `EVENT_RECEIVER_DEFAULTS`, flow collector config) |
| Storage (polls, alerts, rules, suppressions, SLA) | `routes/db/monitoring.py` (`create_monitoring_alert`, `set_alert_created_hook`, `resolve_monitoring_alerts` (every resolve goes through `_resolve_alerts_where`), `rollup_sla_metrics`) |
| Who is polled, how often | `netcontrol/poll_schedule.py`, `netcontrol/monitoring_mode.py` (`full`/`ping`/`source`/`off`), `netcontrol/monitored_hosts.py`, `netcontrol/managed_targets.py` |
| SNMP helpers (get/walk, engine, secrets) | `netcontrol/routes/snmp.py` (no routes), `netcontrol/snmp_health.py` (`HealthCheck`), `netcontrol/health_checks.py` (`CHECKS`, `METRICS`) |
| Per-domain health modules | `module_health`, `environment_health`, `poe_health`, `routing_health`, `ha_health`, `layer2_health`, `ipsec_health`, `qos_health`, `wireless_health`, `dhcp_pools`, `route_monitor`, `interface_rules`, `device_restart`, `custom_oids` (all `netcontrol/*.py`) |
| Vendor poll extras | `integrations/apc/snmp.py`, `integrations/synology/snmp.py`, `integrations/opnsense/health.py` (via `_VENDOR_ALERTS`, `_VENDOR_STATES`) |
| Metric samples, rollups, vendor OID map, trap/syslog receivers | `netcontrol/routes/metrics_engine.py` (`VENDOR_OID_DEFAULTS`, `resolve_oids_for_device`, `emit_metric_samples_from_poll`, `_downsampling_loop`, `start_trap_receiver`, `handle_syslog_message`) |
| Traps | `netcontrol/snmp_trap_codec.py`, `snmpv3_traps.py`, `snmpv3_engine.py`, `routes/db/snmp_engine.py`, `netcontrol/snmp_traps/` (OID registry per vendor, `name_trap`), `netcontrol/trap_rules.py` |
| Syslog | `netcontrol/syslog_rules.py` (`process_syslog_batch`), `syslog_vendor_formats.py`, `syslog_stream.py` (TCP/TLS), `syslog_tls.py`, `netcontrol/routes/syslog_rules.py` (API, also trap rules) |
| Listener allowlist / rate limit | `netcontrol/listener_sources.py` (`SourceGuard`, `GUARDS`) |
| Flows | `netcontrol/routes/flow_collector.py` (NetFlow v5/v9, IPFIX, sFlow), `netcontrol/flow_asn.py`, `routes/db/flows.py` |
| Baselines | `netcontrol/routes/baseline_alerting.py`, `routes/db/baselines.py` |
| Notifications | `netcontrol/routes/notification_channels.py` (`on_alert_created`), `netcontrol/chatops/notify.py`; links in alert text: `netcontrol/public_url.py` (`absolute_url`, admin setting `public_url`) |
| Event webhooks / SIEM | `netcontrol/routes/webhooks.py` (object changes), `netcontrol/routes/siem_forwarder.py` (audit events) |
| Maintenance windows | `netcontrol/routes/maintenance_windows.py`, `routes/db/maintenance.py` |
| Remote pollers | `netcontrol/remote_poller.py` (agent), `remote_poller_protocol.py`, `remote_pollers.py` (central split + `poller_offline`), `netcontrol/routes/remote_pollers.py` |
| FDM API poll | `netcontrol/integrations/cisco_fdm/collector.py` (`fdm_poll_loop` -> `_process_poll_result`) |
| Topology overlay of alerts | `netcontrol/routes/topology_monitoring.py`, `routes/db/topology_overlay.py` |
| Host health reasons (state and why, per host) | `netcontrol/host_health.py`, `routes/db/host_health.py`; `GET /api/monitoring/hosts/{id}/health`, the `health` of poll and Dashboard rows, the `reason` of each alert |

Docs: `docs/monitoring.md`, `docs/sla-monitoring.md`, `docs/snmp-traps.md`,
`docs/syslog-rules.md`, `docs/flow-collector.md`, `docs/alert-notification-channels.md`,
`docs/webhooks.md`, `docs/maintenance-windows.md`, `docs/remote-pollers.md`.

## Data flow

```
_monitoring_poll_loop (app.py background loop; every poll_sleep, enabled flag)
  _run_monitoring_poll_once: rules + active suppressions loaded once per cycle
    _build_poll_targets -> remote_pollers.split_remote_targets -> _due_poll_targets (poll_schedule)
    _poll_target -> _poll_host_monitoring(host, cred, snmp_cfg)       POLL
        ICMP (routes/icmp.ping_host), SNMP (resolve_oids_for_device + health_checks reads),
        SSH CLI part every cli_poll_interval_seconds (VPN, routes, DHCP; carried between)
    _process_poll_result(h, res, rules, suppressions)                 STORE
        db.create_monitoring_poll -> monitoring_polls
        _track_availability_from_poll -> availability_transitions (host + interfaces)
        compute_interface_rates, dhcp_pools.record_poll, qos_health.record_poll
        _evaluate_alerts_for_poll                                      EVALUATE
            built-in checks (cpu/memory/interface_down/vpn_down, _VENDOR_ALERTS,
            health_checks.CHECKS, ipsec/qos/wireless/dhcp, critical interfaces, events)
            + user alert_rules (consecutive streaks, interface rules)
            -> db.create_monitoring_alert(dedup_key, cooldown, hold_acknowledged)   ALERT
        emit_metric_samples_from_poll -> metric_samples; interface_ts
        baseline_alerting.evaluate_baseline_alerts_for_poll; route_monitor.process_capture
    _evaluate_host_reachability (host_down / host_unreachable root cause)
    remote_pollers.evaluate_offline; _resolve_expired_poll_events; retention (throttled)
create_monitoring_alert NEW row only -> _alert_created_hook = notification_channels.on_alert_created  NOTIFY
    -> per-channel bounded queue (email, PagerDuty, webhook, Teams, Slack/Webex, Matrix/Session)
_alert_escalation_loop -> _run_alert_escalation (severity bump after escalation_after_minutes)
```

Other producers of `monitoring_alerts` (same hook, same channels): trap and syslog
rules, topology availability, vendor alert feeds, synthetic probes, path tests,
remote poller offline, OPNsense rule-change checks, route monitor. Software alerts
use `software_alerts` and call the channels directly.

Traps/syslog: UDP (default ports 10162 / 1514, off by default) or syslog TCP/TLS ->
`listener_sources` guard -> decode (v1/v2c codec, v3 USM in `snmpv3_traps`) ->
batched into `trap_syslog_events` -> believed rows (source is an inventory host,
community/USM check) -> `trap_rules.process_trap_batch` / `syslog_rules.process_syslog_batch`
-> alerts `alert_type` `trap`/`syslog`, metric `trap_<key>`/`syslog_<key>`, plus
config-backup/drift trigger and `monitoring_repoll`. Custom trap and syslog rules both
live in `syslog_alert_rules`.

## Inventory and topology SLA workflows

**Shared schedule.** `lifespan` in `netcontrol/app.py` starts `_sla_rollup_loop`
(`netcontrol/routes/monitoring.py`). While monitoring is enabled it calls `run_sla_cycle`
on `sla_rollup_interval_seconds` (default 3,600 plus jitter; setting in `netcontrol/routes/state.py`).
`POST /api/sla/evaluate` runs the same pass on demand (admin only). That pass rolls up host
polls, then evaluates host and topology targets. Both classify values with `classify_sla_value`:
`met`, `warn`, `breach`, or `no_data`. A target's `provider` decides which evaluator handles it.

| Stage | Inventory hosts (poll results) | Topology entities (vendor state) |
|---|---|---|
| Ingest | `_process_poll_result` in `netcontrol/routes/monitoring.py` accepts central, manual and remote poll results; the inventory FDM loop also calls it. | After a collection is stored, `_availability_changed` in `netcontrol/routes/meraki_topology.py` calls `record_snapshot_states` in `netcontrol/routes/topology_availability.py`. Cloud discoveries enter through `cloud_availability_changed`. `read_source` in `netcontrol/routes/source_status.py` updates already-tracked states without storing measurements or adding/removing entities. |
| Persist | `create_monitoring_poll` in `routes/db/monitoring.py` writes `monitoring_polls`. `_track_availability_from_poll` writes changed host/interface states via `record_availability_transitions_batch` in `routes/db/metrics.py`. | `apply_topology_entity_states` in `routes/db/topology_availability.py` updates `topology_entity_state` and `topology_availability_transitions`; full collections also call `record_topology_entity_metrics` for reported measurements. |
| Read the window | `get_sla_host_metrics` in `routes/db/monitoring.py` combines polls with hourly/daily `sla_metrics` from `rollup_sla_metrics`. **SLA uptime is successful polls divided by total polls.** The separate Availability summary (`get_availability_summary` in `routes/db/metrics.py`) calculates duration from transitions. | `get_topology_availability_summary` and `topology_uptime` in `routes/db/topology_availability.py` calculate **time-weighted uptime**: degraded counts as available; unknown time is excluded. `get_topology_entity_metric_values` reads latency, jitter and loss from available vendor samples and daily rollups. |
| Retain | `_run_retention_cleanup_throttled` purges raw polls at `retention_days`. Rollups and host transitions use `sla_retention_days`; `delete_old_availability_transitions` keeps the newest pre-cutoff transition per entity as an opening state. | The same cleanup calls `purge_topology_availability(retention_days, sla_retention_days)`: transitions keep `sla_retention_days` (as a host's), entities unseen for `retention_days` are pruned. `purge_topology_entity_metrics` keeps daily metrics and SLA status history for `sla_retention_days`. |
| Evaluate and record | `evaluate_sla_targets` in `netcontrol/routes/monitoring.py` evaluates enabled targets without a provider, for eligible host/group members, and writes `sla_target_status` and `sla_target_status_history`. | `evaluate_topology_sla_targets` in `netcontrol/routes/topology_sla.py` evaluates enabled provider targets, optionally narrowed by source and entity type/ID. It writes `topology_sla_target_status` and `topology_sla_target_status_history`. |
| Alert and deliver | `_raise_sla_alert` creates or bumps a `sla_breach` alert in `monitoring_alerts`; `met` resolves it. Suppressions block alerts, not status recording. New alert rows use the `on_alert_created` hook in `netcontrol/routes/notification_channels.py`. | The evaluator alerts only when status worsens to `warn`/`breach`, unless the entity is muted. `deliver_alert` in `netcontrol/routes/topology_availability.py` stores a monitoring alert for a matched inventory host; otherwise it calls `on_alert_created` directly. `met` resolves a stored alert (`_resolve_met`, `SLA_MET_RESOLVED_BY`, as a host's); a channel-only notice has nothing to resolve. |

**Start with these tests**, not the whole monitoring suite:

| Question | Tests |
|---|---|
| Host rollups, alerts, and retention | `tests/test_sla_evaluation.py` (`test_summary_spans_polls_purged_by_retention`, `test_evaluation_alerts_dedup_escalate_and_record_history`); `tests/test_monitoring.py` for host/interface transitions. |
| Topology state, uptime, retention, and alerting | `tests/test_topology_availability.py` (`test_uptime_is_time_weighted_and_ignores_unknown_time`, `test_monitoring_retention_cleanup_purges_topology_availability`, `test_reported_metrics_are_stored_and_outlive_the_raw_retention`, `test_topology_sla_targets_are_evaluated_and_alert_once`); `tests/test_source_status_read.py` for status-only ingestion. |
| Notification selection or delivery | `tests/test_notification_channels.py` (severity, channel selection, queue, retry). |

## Retention: raw vs rollups

| Data | Kept | Setting |
|---|---|---|
| `monitoring_polls`, `monitoring_alerts`, route snapshots, topology raw metrics, vendor/Meraki alerts | 30 d | `retention_days` |
| `sla_metrics` (hourly/daily), host `availability_transitions`, topology transitions, SLA status history, topology metric daily rollups, service history | 400 d | `sla_retention_days` (365-day window must be real) |
| `metric_samples` raw / hourly / daily | 48 h / 30 d / 365 d | `metrics_engine.run_retention_cleanup` constants |
| `interface_ts` + rollups | 35 d | `INTERFACE_TS_RETENTION_DAYS` |
| `trap_syslog_events` | 30 d | hard-coded in `run_retention_cleanup` |

Cleanup runs from the poll cycle at most every `retention_interval_seconds`.

## Background loops

Recipe: the `add-background-loop` skill. Every poller, collector, sync and
prune job is an `async def *_loop()`; the loop contract is in
[app-and-auth.md](app-and-auth.md) "Startup". Every loop, where it is
started and its sleep: `agent-index/generated/background-loops.md`.

- **Started** from the tuple in `lifespan`, or, when a setting turns it on or
  off, by a start/stop pair that keeps the task in a module global and
  cancels and awaits it (`_ensure_aggregation_task` in `flow_collector.py`,
  `start_dispatcher` in `notification_channels.py`, `siem_forwarder.py` and
  `webhooks.py`, `start_recorder` in `object_changes.py`).
- **Settings** are read from `state.<NAME>_CONFIG` on every pass: an admin
  PUT replaces the dict, so a copy taken at import goes stale. The IPAM sync
  schedule shows the whole pattern: `update_ipam_sync_config_api` saves auth
  setting `ipam_sync`, `_load_persisted_security_settings` loads it, and
  `wake_ipam_sync` wakes `_ipam_sync_loop` so a new interval applies at once.
  `DHCP_SYNC_CONFIG` has no API.
- **Waiting:** `netcontrol/schedule_wake.py` `run_on_schedule` is the one
  wait-and-pass loop body: a `ScheduleWake` a settings PUT wakes, an interval
  and an enabled callable read each pass, a pass whose failure is logged.
  `pass_on_wake` runs the pass on a wake (the IPAM snapshot loop, which looks
  every 15 minutes and claims `run:ipam_snapshot` once per interval) instead
  of only re-reading the interval (`_ipam_sync_loop`).
- **Several processes:** `templates/run.py` starts one uvicorn process, but
  nothing elects a leader; each process that shares the database runs every
  loop. Work that must happen once claims it in the database:
  `claim_scheduled_run` (row `run:<name>` in `auth_settings`), row claims
  with `FOR UPDATE SKIP LOCKED` (`claim_due_synthetic_probes`,
  `claim_due_path_tests`, `claim_due_cert_scans`), a feed lease
  (`claim_vendor_alert_feed`). Syslog and trap state is restored only where
  `receiver_running` is true. `ha_health.py` is device redundancy, not app HA.
- **Testing:** call the pass (`_run_monitoring_poll_once` in
  `tests/test_poll_intervals.py`, `run_sla_cycle`, `prune_once`). For the
  loop itself, set its interval helper to 0 and make the pass raise once, then
  `asyncio.CancelledError` (`tests/test_ldap_recheck.py`); patching
  `asyncio.sleep` on a module replaces it for the whole process until
  teardown. `admin_client` (`tests/mcp_helpers.py`) enters the `TestClient`,
  which runs `lifespan` and starts the loops after their jitter; a test whose
  seeded rows a loop would change patches `_start_jittered`
  (`tests/test_dashboard_checks.py`).

## Recipes: add a metric or an alert type

Steps: the `add-monitoring-metric-or-alert` skill (`.claude/skills/add-monitoring-metric-or-alert/SKILL.md`).

## Reuse, don't rewrite

- Alert creation/dedup/hold/cooldown: `db.create_monitoring_alert`; open keys: `db.list_open_monitoring_alert_keys`.
- Suppression match: `monitoring.suppression_active` (same rule as SQL); for an alert sent through
  `topology_availability.deliver_alert` (a host or none), `alert_suppressed(host, metric)`.
- Producers outside the poll that raise, escalate and resolve on level changes and keep their
  levels: `dhcp_pools.record_api_pools` (`dhcp_pools.level`), `ipam_snapshots.evaluate_fill_alerts`
  (`ipam_subnet_alerts`; one key per subnet and VRF, raised to critical with `db.escalate_alert`).
- Threshold compare: `_check_threshold`; SLA classification: `classify_sla_value`.
- A host's state and open reasons (down, alerts, interfaces, SLA, certificates, probes, services, vendor faults): `host_health.health_for_hosts` (set-based, any number of hosts), `host_health.alert_reason` for one alert row.
- SNMP: `netcontrol/routes/snmp._snmp_get_values`, `_snmp_walk`, `by_last_index`, `_resolve_snmp_secrets`; OIDs: `resolve_oids_for_device` (DB override -> built-in -> `_fallback`).
- Interface rates/counters: `metrics_engine.compute_interface_rates`, `_counter_delta`.
- Item health tables: `snmp_health.select`, `alert_checks`, `cleared_keys`.
- Outbound HTTP for channels/webhooks: `netcontrol/routes/outbound_http.py` SSRF guard.

## Gotchas

- Maintenance windows only gate deployments; they do NOT silence alerts or SLA. Use alert suppressions.
- The notification hook fires only on a NEW alert row; dedup bumps and reopen-within-cooldown never notify.
- A value the poll did not read must resolve nothing: check `_metric_read_from_poll`, `vpn_read`, `routes_read`, empty `if_details`.
- Rule streaks (`_RULE_STREAKS`) and CLI cadence state are in memory: reset on restart.
- Hosts in mode `source`/`off`, hosts awaiting address confirmation, and hosts assigned to a remote poller are never polled centrally; they are not "down".
- Remote pollers do SNMP + ping only, never SSH, and never poll API vendors.
- Trap/syslog/flow receivers accept only inventory-host sources by default (`listener_sources`); a test sender must be an inventory host or in `extra_cidrs`.
- `metrics_engine.py` hosts the trap and syslog receivers despite its name.

Related: [integrations.md](integrations.md), [other-subsystems.md](other-subsystems.md),
[app-and-auth.md](app-and-auth.md) (background loops, feature gates),
[database.md](database.md), [../operations.md](../operations.md).
