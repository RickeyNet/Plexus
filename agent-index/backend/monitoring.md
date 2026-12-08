# Monitoring, alerting and notification

Read this when you touch the inventory poll, SNMP/ICMP/SSH health reads, alert
rules/suppressions, SLA targets and rollups, SNMP traps, syslog rules, the flow
collector, notification channels/webhooks/SIEM, remote pollers or retention.
API-collected vendors (Meraki, Cato, clouds...) feed the separate topology
tracker: see [integrations.md](integrations.md). Route list and gates:
[../generated/api-routes/](../generated/api-routes/README.md); tables:
[../generated/db-tables.md](../generated/db-tables.md).

## Key files

| Concern | File / symbol |
|---|---|
| Poll loop, alert evaluation, SLA, availability, monitoring API (4k lines) | `netcontrol/routes/monitoring.py`: `_monitoring_poll_loop`, `_run_monitoring_poll_once`, `_poll_host_monitoring`, `_process_poll_result`, `_evaluate_alerts_for_poll`, `_evaluate_host_reachability`, `run_sla_cycle`, `evaluate_sla_targets`, `_run_retention_cleanup_throttled` |
| Monitoring settings + defaults | `netcontrol/routes/state.py` (`MONITORING_DEFAULTS`, `EVENT_RECEIVER_DEFAULTS`, flow collector config) |
| Storage (polls, alerts, rules, suppressions, SLA) | `routes/db/monitoring.py` (`create_monitoring_alert`, `set_alert_created_hook`, `resolve_monitoring_alerts`, `rollup_sla_metrics`) |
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
| Notifications | `netcontrol/routes/notification_channels.py` (`on_alert_created`), `netcontrol/chatops/notify.py` |
| Event webhooks / SIEM | `netcontrol/routes/webhooks.py` (object changes), `netcontrol/routes/siem_forwarder.py` (audit events) |
| Maintenance windows | `netcontrol/routes/maintenance_windows.py`, `routes/db/maintenance.py` |
| Remote pollers | `netcontrol/remote_poller.py` (agent), `remote_poller_protocol.py`, `remote_pollers.py` (central split + `poller_offline`), `netcontrol/routes/remote_pollers.py` |
| FDM API poll | `netcontrol/integrations/cisco_fdm/collector.py` (`fdm_poll_loop` -> `_process_poll_result`) |
| Topology overlay of alerts | `netcontrol/routes/topology_monitoring.py`, `routes/db/topology_overlay.py` |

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
_sla_rollup_loop -> run_sla_cycle: rollup_sla_metrics (hourly/daily sla_metrics)
    -> evaluate_sla_targets (hosts) + topology_sla.evaluate_topology_sla_targets (provider targets)
    -> record status/history -> sla_breach alerts; met resolves them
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

## Retention: raw vs rollups

| Data | Kept | Setting |
|---|---|---|
| `monitoring_polls`, `monitoring_alerts`, route snapshots, topology raw metrics, topology transitions, vendor/Meraki alerts | 30 d | `retention_days` |
| `sla_metrics` (hourly/daily), host `availability_transitions`, SLA status history, topology metric daily rollups, service history | 400 d | `sla_retention_days` (365-day window must be real) |
| `metric_samples` raw / hourly / daily | 48 h / 30 d / 365 d | `metrics_engine.run_retention_cleanup` constants |
| `interface_ts` + rollups | 35 d | `INTERFACE_TS_RETENTION_DAYS` |
| `trap_syslog_events` | 30 d | hard-coded in `run_retention_cleanup` |

Cleanup runs from the poll cycle at most every `retention_interval_seconds`.

## Recipes: add a metric or an alert type

Steps: the `add-monitoring-metric-or-alert` skill (`.claude/skills/add-monitoring-metric-or-alert/SKILL.md`).

## Reuse, don't rewrite

- Alert creation/dedup/hold/cooldown: `db.create_monitoring_alert`; open keys: `db.list_open_monitoring_alert_keys`.
- Suppression match: `monitoring.suppression_active` (same rule as SQL).
- Threshold compare: `_check_threshold`; SLA classification: `classify_sla_value`.
- SNMP: `netcontrol/routes/snmp._snmp_get_values`, `_snmp_walk`, `by_last_index`, `_resolve_snmp_secrets`; OIDs: `resolve_oids_for_device` (DB override -> built-in -> `_fallback`).
- Interface rates/counters: `metrics_engine.compute_interface_rates`, `_counter_delta`.
- Item health tables: `snmp_health.select`, `alert_checks`, `cleared_keys`.
- Outbound HTTP for channels/webhooks: `netcontrol/routes/outbound_http.py` SSRF guard.

## Gotchas

- Maintenance windows only gate deployments; they do NOT silence alerts or SLA. Use alert suppressions.
- The notification hook fires only on a NEW alert row; dedup bumps and reopen-within-cooldown never notify.
- A value the poll did not read must resolve nothing: check `_metric_read_from_poll`, `vpn_read`, `routes_read`, empty `if_details`.
- Rule streaks (`_RULE_STREAKS`) and CLI cadence state are in memory: reset on restart.
- SLA targets with a `provider` are skipped by `evaluate_sla_targets` and handled by `topology_sla`; host alert suppressions do not apply to topology targets.
- Hosts in mode `source`/`off`, hosts awaiting address confirmation, and hosts assigned to a remote poller are never polled centrally; they are not "down".
- Remote pollers do SNMP + ping only, never SSH, and never poll API vendors.
- Trap/syslog/flow receivers accept only inventory-host sources by default (`listener_sources`); a test sender must be an inventory host or in `extra_cidrs`.
- Topology availability transitions are purged at `retention_days`, unlike host transitions (see [integrations.md](integrations.md)).
- `metrics_engine.py` hosts the trap and syslog receivers despite its name.

Related: [integrations.md](integrations.md), [other-subsystems.md](other-subsystems.md),
[app-and-auth.md](app-and-auth.md) (background loops, feature gates),
[database.md](database.md), [../operations.md](../operations.md).
