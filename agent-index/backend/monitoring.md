# Monitoring, alerting and notification

Read this for the inventory poll, SNMP/ICMP/SSH health reads, alert
rules/suppressions, SLA targets and rollups, SNMP traps, syslog rules, the flow
collector, notification channels/webhooks/SIEM, remote pollers or retention.
SLA or availability: start at [SLA workflows](#inventory-and-topology-sla-workflows).
Vendor collection: [integrations.md](integrations.md). Route list and gates:
[../generated/api-routes/](../generated/api-routes/README.md); tables:
[../generated/db-tables.md](../generated/db-tables.md).

## Key files

| Concern | File / symbol |
|---|---|
| Poll loop, alert evaluation, SLA, availability, monitoring API | `netcontrol/routes/monitoring.py`: `_monitoring_poll_loop`, `_run_monitoring_poll_once`, `_poll_host_monitoring`, `_process_poll_result`, `_evaluate_alerts_for_poll`, `_evaluate_host_reachability`, `run_sla_cycle`, `evaluate_sla_targets`, `run_retention_cleanup` |
| Monitoring settings + defaults | `netcontrol/routes/state.py` (`MONITORING_DEFAULTS`, `EVENT_RECEIVER_DEFAULTS`, flow collector config) |
| Storage (polls, alerts, rules, suppressions, SLA) | `routes/db/monitoring.py` (`create_monitoring_alert`, `set_alert_created_hook`, `resolve_monitoring_alerts` (all resolves: `_resolve_alerts_where`), `rollup_sla_metrics`) |
| Who is polled, how often | `netcontrol/poll_schedule.py`, `netcontrol/monitoring_mode.py` (`full`/`ping`/`source`/`off`), `netcontrol/monitored_hosts.py`, `netcontrol/managed_targets.py` |
| SNMP helpers (get/walk, engine, secrets) | `netcontrol/routes/snmp.py` (no routes), `netcontrol/snmp_health.py` (`HealthCheck`), `netcontrol/health_checks.py` (`CHECKS`, `METRICS`) |
| Per-domain health modules | `module_health`, `environment_health`, `poe_health`, `routing_health`, `ha_health`, `layer2_health`, `ipsec_health`, `qos_health`, `wireless_health`, `dhcp_pools`, `route_monitor`, `interface_rules`, `device_restart`, `custom_oids`, `measured_values` (all `netcontrol/*.py`) |
| Vendor poll extras | `integrations/apc/snmp.py`, `integrations/synology/snmp.py`, `integrations/opnsense/health.py` (via `_VENDOR_ALERTS`, `_VENDOR_STATES`) |
| CPU / memory from OID walks | `netcontrol/cpu_memory.py`; `tests/test_cpu_memory_reads.py` (per vendor family) |
| Custom pollers: OID profiles, MIBs, walk, REST | `netcontrol/custom_oids.py`, `safe_expr.py`, `snmp_mibs.py`, `rest_pollers.py`; routes `reporting.py`, `rest_pollers.py` |
| Status poll; interface choices and walks | `netcontrol/status_poll.py`, `interface_choices.py` |
| Interface history tiers, day partitions, capacity trend (`interface_utilization_trends`) | `netcontrol/interface_history.py`, `routes/db/interface_history.py` |
| Metric samples, rollups, vendor OID map, trap/syslog receivers | `netcontrol/routes/metrics_engine.py` (`VENDOR_OID_DEFAULTS`, `resolve_oids_for_device`, `emit_metric_samples_from_poll`, `_downsampling_loop`, `start_trap_receiver`, `handle_syslog_message`) |
| Traps | `netcontrol/snmp_trap_codec.py`, `snmpv3_traps.py`, `snmpv3_engine.py`, `routes/db/snmp_engine.py`, `netcontrol/snmp_traps/` (OID registry per vendor, `name_trap`), `netcontrol/trap_rules.py` |
| Event viewer | `netcontrol/routes/event_viewer.py` |
| Syslog | `netcontrol/syslog_rules.py` (`process_syslog_batch`), `syslog_vendor_formats.py`, `syslog_stream.py` (TCP/TLS), `syslog_tls.py`, `netcontrol/routes/syslog_rules.py` (API, also trap rules) |
| Source allowlist, rates; telemetry | `netcontrol/listener_sources.py`, `telemetry_receiver.py` |
| Flows | `netcontrol/routes/flow_collector.py` (NetFlow v5/v9, IPFIX, sFlow, flow alerts), `netcontrol/flow_asn.py`, `routes/db/flows.py` |
| Baselines | `netcontrol/routes/baseline_alerting.py`, `routes/db/baselines.py` |
| Running state checks | `netcontrol/running_checks.py` (pure), `netcontrol/routes/running_checks.py` (API, loop, runs; parsers: `device_state.py`) |
| Notifications | `netcontrol/routes/notification_channels.py` (`on_alert_created`), outbox `routes/db/notification_outbox.py`, in `netcontrol/`: `chatops/notify.py`, `public_url.py` (links), `escalation_policies.py`, `alert_tickets.py` (ServiceNow, Jira, Opsgenie; inbound ack: `alert_inbound.py`) |
| Event webhooks / SIEM | `netcontrol/routes/webhooks.py` (object changes), `netcontrol/routes/siem_forwarder.py` (audit events; alerts: `enqueue_alert`) |
| Maintenance windows | `netcontrol/routes/maintenance_windows.py`, `routes/db/maintenance.py` |
| Remote pollers | `netcontrol/remote_poller.py` (agent), `remote_poller_relay.py`, `remote_poller_protocol.py`, `remote_pollers.py` (split, `CheckPlan`), `netcontrol/routes/remote_pollers.py` |
| FDM API poll | `netcontrol/integrations/cisco_fdm/collector.py` (`fdm_poll_loop` -> `_process_poll_result`) |
| Topology overlay of alerts | `netcontrol/routes/topology_monitoring.py`, `routes/db/topology_overlay.py` |
| A poll that did not happen | `netcontrol/routes/monitoring.py`: `failed_poll_result`, `poll_failure_text`, `_store_failed_poll`, `_backoff_skip_text`; `netcontrol/poll_staleness.py` (`not_polled` alert, `evaluate`); `routes/db/poll_intervals.py` `get_last_poll_states` |
| Own poller health, `poller_behind` | `netcontrol/poller_health.py` |
| Incidents (root cause, site, window) | `netcontrol/incidents.py` (`group_new_alert`: `db.set_alert_grouping_hook`), `routes/db/incidents.py` |
| Host health | `netcontrol/host_health.py`, `health_history.py`, `routes/db/host_health.py`; `/api/monitoring/hosts/{id}/health`, `/health-history`, `/health-rollup`, `/health-trend`, `health` of poll and Dashboard rows, alert `reason` |

Docs (`docs/`): `monitoring.md`, `sla-monitoring.md`, `snmp-traps.md`, `syslog-rules.md`,
`flow-collector.md`, `alert-notification-channels.md`, `webhooks.md`,
`maintenance-windows.md`, `remote-pollers.md`.

## Data flow

```
_monitoring_poll_loop (app.py; sleep _poll_sleep_seconds(elapsed), from the last sweep's START)
  _run_monitoring_poll_once: rules + active suppressions loaded once per cycle
    _build_poll_targets -> remote_pollers.split_remote_targets -> _due_poll_targets (poll_schedule)
    _poll_target -> _poll_host_monitoring(host, cred, snmp_cfg)       POLL
        timeout / exception / backoff skip -> _store_failed_poll (failed_poll_result, status error)
        ICMP (routes/icmp.ping_host), SNMP (resolve_oids_for_device + health_checks reads),
        SSH CLI part every cli_poll_interval_seconds (VPN, routes, DHCP; carried between)
    result -> worker host_id % _result_worker_count, poll order: _HOST_STORE_ORDER
    _process_poll_result(h, res, rules, suppressions)                 STORE
        db.create_monitoring_poll -> monitoring_polls
        _track_availability_from_poll -> availability_transitions (host + interfaces)
        compute_interface_rates, dhcp_pools.record_poll, qos_health.record_poll
        _evaluate_alerts_for_poll                                      EVALUATE
            built-in checks (cpu/memory/interface_down/vpn_down, _VENDOR_ALERTS,
            health_checks.CHECKS, ipsec/qos/wireless/dhcp, critical interfaces, events)
            + user alert_rules (alert_rule_conditions; interface rules)
            -> db.create_monitoring_alert(dedup_key, cooldown, hold_acknowledged)   ALERT
        emit_metric_samples_from_poll -> metric_samples; interface_ts
        baseline_alerting.evaluate_baseline_alerts_for_poll; route_monitor.process_capture
    _evaluate_host_reachability (host_down / host_unreachable root cause)
    _evaluate_not_polled -> poll_staleness.evaluate (not_polled; full sweeps only)
    remote_pollers.evaluate_offline; _resolve_expired_poll_events
    health_history.record -> host_health_transitions
status_poll.run_pass: ping + ifOperStatus; a change -> schedule_repoll
create_monitoring_alert NEW row only -> _alert_created_hook = notification_channels.on_alert_created  NOTIFY
    -> notification_outbox row per channel -> _channel_loop (severity first, `concurrency` at once)
    -> _alert_raised_hook (app._on_alert_raised): alert_commands, running_checks
_alert_escalation_loop -> _run_alert_escalation (severity bump after escalation_after_minutes)
    -> db.escalate_alert -> same hook, event "escalated" (also SLA warn->breach, IPAM fill)
    + escalation_policies.run_policy_pass
```

Other producers (same hook and channels): trap/syslog rules, topology
availability and SLA, vendor feeds, probes, path tests, services, Cato
checks, poller offline, OPNsense rule changes, route monitor. Software
alerts: `software_alerts`, channels called directly.

Traps/syslog: UDP (default ports 10162 / 1514, off by default) or syslog TCP/TLS ->
`listener_sources` guard -> decode (v1/v2c codec, v3 USM in `snmpv3_traps`) ->
queued (`_trap_event_buffer`, `_syslog_event_buffer`: own caps and drop
counts) -> batched into `trap_syslog_events` -> believed rows (source is an inventory host,
community/USM check) -> `trap_rules.process_trap_batch` / `syslog_rules.process_syslog_batch`
-> alerts `alert_type` `trap`/`syslog`, metric `trap_<key>`/`syslog_<key>`, plus
config-backup/drift trigger and `monitoring_repoll`. Custom trap and syslog rules:
`syslog_alert_rules`.

## Inventory and topology SLA workflows

**Shared schedule.** `lifespan` in `netcontrol/app.py` starts `_sla_rollup_loop`
(`netcontrol/routes/monitoring.py`). While monitoring is enabled it calls `run_sla_cycle`
on `sla_rollup_interval_seconds` (default 3,600 plus jitter; setting in `netcontrol/routes/state.py`).
`POST /api/sla/evaluate` runs the same pass on demand (admin only). That pass rolls up host
polls, then evaluates host and topology targets. Both classify values with `classify_sla_value`:
`met`, `warn`, `breach`, or `no_data`. A target's `provider` decides which evaluator handles it.

| Stage | Inventory hosts (poll results) | Topology entities (vendor state) |
|---|---|---|
| Ingest | `_process_poll_result` (`monitoring.py`): central, manual, remote and FDM poll results. | After a collection is stored, `_availability_changed` in `netcontrol/routes/meraki_topology.py` calls `record_snapshot_states` in `netcontrol/routes/topology_availability.py`. Cloud discoveries enter through `cloud_availability_changed`. `read_source` in `netcontrol/routes/source_status.py` updates already-tracked states without storing measurements or adding/removing entities. |
| Persist | `create_monitoring_poll`. `_track_availability_from_poll` writes changed host/interface states via `record_availability_transitions_batch` (`routes/db/metrics.py`). | `apply_topology_entity_states` in `routes/db/topology_availability.py` updates `topology_entity_state` and `topology_availability_transitions`; full ones also `record_topology_entity_metrics`. |
| Read the window | `get_sla_host_metrics` (`routes/db/monitoring.py`): polls plus `sla_metrics` rollups; **uptime time-weighted** from `availability_transitions` (`get_host_uptime`), unknown left out. | `get_topology_availability_summary`, `topology_uptime` (= `time_weighted_uptime`) in `routes/db/topology_availability.py`: **time-weighted uptime**, degraded counts as up, unknown left out. `get_topology_entity_metric_values` reads latency, jitter, loss (samples, daily rollups). |
| Retain | `run_retention_cleanup` purges raw polls at `retention_days`. Rollups, host transitions: `sla_retention_days`; `delete_old_availability_transitions` keeps each entity's newest pre-cutoff one as opening state. | `purge_topology_availability`: transitions keep `sla_retention_days`, unseen entities `retention_days`. `purge_topology_entity_metrics` keeps daily metrics and SLA history as long. |
| Evaluate and record | `evaluate_sla_targets` (`monitoring.py`): enabled non-provider targets, host/group members; writes `sla_target_status` (+ history). | `evaluate_topology_sla_targets` (`netcontrol/routes/topology_sla.py`): enabled provider targets, by source/entity type/ID if given; writes `topology_sla_target_status` (+ history). |
| Alert and deliver | `_raise_sla_alert` creates or bumps a `sla_breach` alert in `monitoring_alerts`; `met` resolves it. Suppressions block alerts, not status recording. New alert rows reach `notification_channels.on_alert_created`. | The evaluator alerts only when status worsens to `warn`/`breach`, unless muted. `deliver_alert` (subject `entity`) raises on the matched host or none; warn to breach escalates; `met` resolves (`_resolve_met`). |

**Start with**:

| Question | Tests |
|---|---|
| Host rollups, alerts, retention | `tests/test_sla_evaluation.py`; host uptime: `tests/test_metrics_set_based_queries.py`, `tests/test_poll_staleness.py`; transitions: `tests/test_monitoring.py` |
| Topology state, uptime, retention, alerting | `tests/test_topology_availability.py`; status-only: `tests/test_source_status_read.py` |
| Notification routing, delivery | `tests/test_notification_channels.py` |

## Retention: raw vs rollups

| Data | Kept | Setting |
|---|---|---|
| `monitoring_polls`, `monitoring_alerts` (closed only, aged from closing; open and held kept: `delete_old_monitoring_alerts`), route snapshots, topology raw metrics, vendor/Meraki alerts | 30 d | `retention_days` |
| `sla_metrics` (hourly/daily), host `availability_transitions`, `host_health_transitions`, topology transitions, SLA status history, topology metric daily rollups, service history | 400 d | `sla_retention_days` (365-day window must be real) |
| `metric_samples` raw / hourly / daily | 48 h / 30 d / 365 d | `metrics_engine.run_retention_cleanup` constants |
| `interface_ts` (day partitions; `chunked_delete` per partition) + 30-min rollups | 35 d | `interface_detail_retention_days` |
| `interface_ts_tiers` hourly / daily (p95) | 60 d / 400 d | `interface_hourly_retention_days` / `interface_daily_retention_days` |
| `trap_syslog_events` | 30 d | `event_retention_days` |

Cleanup: `_monitoring_retention_loop`, every `retention_interval_seconds` (one
server); new table: a `_retention_steps` row.

## Background loops

Recipe: the `add-background-loop` skill. Every poller, collector, sync and
prune job is an `async def *_loop()`; the loop contract is in
[app-and-auth.md](app-and-auth.md) "Startup". Every loop, where it is
started and its sleep: `agent-index/generated/background-loops.md`.

- **Started** from the `lifespan` tuple, or by a start/stop pair keeping the
  task in a module global (`notification_channels.start_dispatcher`).
- **Settings**: read `state.<NAME>_CONFIG` each pass (a PUT replaces the
  dict). Pattern: `update_ipam_sync_config_api`, `wake_ipam_sync`.
- **Waiting:** `schedule_wake.run_on_schedule` (a PUT wakes its
  `ScheduleWake`; interval and enabled read each pass); `pass_on_wake` runs
  the pass on a wake (IPAM snapshot loop).
- **Active and standby** (`deploy/DEPLOYMENT.md`, `tests/test_standby_server.py`):
  no leader; every process on the database runs every loop, so run-once work
  claims: `claim_scheduled_run` (`run:<name>` in `auth_settings`, gap
  `schedule_wake.claim_gap`), hosts (`claim_poll_hosts`; fake-host sweep tests
  patch it), `SKIP LOCKED` rows (`claim_due_synthetic_probes`, `claim_due_path_tests`,
  `claim_due_cert_scans`), leases (`claim_vendor_alert_feed`, `claim_notification_outbox`).
  Trap/syslog state is restored only where `receiver_running`. `ha_health.py`
  is device redundancy.
- **Testing:** call the pass (`_run_monitoring_poll_once`, `run_sla_cycle`).
  The loop: interval 0, the pass raises once, then `CancelledError`
  (`tests/test_ldap_recheck.py`); patching `asyncio.sleep` is process-wide.
  An entered `TestClient` starts the loops: patch `_start_jittered`.

## Recipes: add a metric or an alert type

Steps: the `add-monitoring-metric-or-alert` skill.

## Reuse, don't rewrite

- Alert creation/dedup/hold/cooldown, one open row per key (unique; a lost race bumps the winner): `db.create_monitoring_alert`; open keys: `db.list_open_monitoring_alert_keys`.
- Suppression match: `maintenance_schedule.suppression_matches`; for an alert sent through
  `topology_availability.deliver_alert` (a host or none), `alert_suppressed(host, metric)`.
- Producers outside the poll that raise, escalate and resolve on level changes: `dhcp_pools.record_api_pools` (`dhcp_pools.level`), `ipam_snapshots.evaluate_fill_alerts`
  (`ipam_subnet_alerts`; one key per subnet and VRF, raised to critical with `db.escalate_alert`).
- Compare: `_check_threshold`; user rule conditions, Test replay: `alert_rule_conditions`; SLA: `classify_sla_value`.
- Uptime: `time_weighted_uptime`; a host's: `get_host_uptime`.
- A host's state and open reasons: `host_health.health_for_hosts`; one alert row: `alert_reason`.
- SNMP: `netcontrol/routes/snmp._snmp_get_values`, `_snmp_walk`, `by_last_index`, `_resolve_snmp_secrets`; OIDs: `resolve_oids_for_device` (DB override -> built-in -> `_fallback`).
- Interface rates/counters: `metrics_engine.compute_interface_rates` (`read_at`: the poll's `poll_read_time`), `_counter_delta` (width: `counter_bits`, `db.INTERFACE_COUNTER_BITS`).
- Whether a down port counts (`interface_down_alert_scope` `network_links`): `monitoring.port_verdicts`, `port_links.load` (last neighbor per port, table `port_last_links`); what a neighbor is: `neighbor_kind.classify`.
- Item health tables: `snmp_health.select`, `alert_checks`, `cleared_keys`.
- Outbound HTTP for channels/webhooks: `netcontrol/routes/outbound_http.py` SSRF guard.

## Gotchas

- Window `silence_alerts` suppresses while open; `exclude_from_sla` spans: `host_state_history`.
- Notices wait in `notification_outbox`; a drop or give-up is a `monitoring_alert_notifications` row (`attempts` 0: dropped).
- Notice routing `target_channel_ids`; rate limit, digest `_claim_pass`; syslog/trap scope `Rule.covers`.
- A NEW alert joins its incident before its notice; pass `root_host_id` when the down host it is behind is known. An opening alert sends `event: incident` instead of its own notice.
- A source resolve sends a recovery notice; a close that is none (mute, rule removed) passes `notify=False`. A hostless alert takes a `subject_kind`.
- Alert `state` (open/acknowledged/resolved, 0205): `acknowledged = 0` iff open; each write sets both (`resolve_alerts_by_operator`, `expire_alert_acknowledgements`)
- The notification hook fires only on a NEW alert row (no dedup bump or reopen in cooldown), except `db.escalate_alert`: one `event: escalated` notice per escalation (new severity vs channel floor, rule's `channel_ids`); never UPDATE `severity` directly.
- A value the poll did not read raises and resolves nothing: rules fire on `_metric_read_from_poll` (`vpn_read`, `routes_read`, empty `if_details`, a failed poll), never on `_metric_value_from_poll`'s 0.
- The rule API (`_validate_alert_rule_fields`) refuses (400) a `metric` `_is_rule_metric` does not know, a `severity`, `escalate_to` or `rule_type` outside `_ALERT_RULE_SEVERITIES` / `_ALERT_RULE_TYPES`.
- An interface counter not read is None in `if_details`, never 0: no rate, the stored counter stays. A rate needs one `interface_stats.counter_source` (`poll`, `poll_32`, `topology_hc`, `topology_32`) on both reads; discovery leaves a poll row under an hour old. `polled_at` is the read time. Rows not monitored leave `if_details` first (`interface_choices`).
- Rule streaks (`_RULE_STREAKS`), CLI cadence: in memory; holds: `alert_rule_holds`; site/tag/type scope: `scope_host_ids`.
- Hosts in mode `source`/`off`, awaiting address confirmation or on a remote poller: never polled centrally, never down or `not_polled`.
- A poll that timed out, raised or was skipped by `_POLL_BACKOFF` stores a failed row (`failed_poll_result`), central or remote: it counts as down. A `not_polled` host gets an `unknown` transition (`poll_staleness.mark_unknown`), which `get_down_host_states` skips. `poll_error`: the exception type only, never its text.
- Remote pollers: SNMP, ping, probes/path tests with their `poller_id` (central skips: `central_check_skips`), syslog/trap/flow relay; no SSH or API vendors.
- Remote results are backfilled oldest first at read time (`_process_poll_result(backfill=True)`); only the newest alerts. Host down: `evaluate_host_reachability_if_due` (once an interval).
- Interface walks stop at `IF_WALK_MAX_ROWS`; a cut sets `poll_error` on an `ok` poll.
- Trap/syslog/flow/telemetry listeners: inventory hosts only by default (`listener_sources`); test senders: one, or in `extra_cidrs`. Rate buckets: `tracked_sources_cap`.
- Newest state per entity: `idx_avail_transitions_entity` (order by `id`).

Related: [integrations.md](integrations.md), [other-subsystems.md](other-subsystems.md),
[app-and-auth.md](app-and-auth.md) (loops, feature gates),
[database.md](database.md), [../operations.md](../operations.md).
