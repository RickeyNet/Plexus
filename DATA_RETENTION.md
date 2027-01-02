# Plexus - Data Retention

How long Plexus keeps each class of operational data, where the setting
lives, and how cleanup is triggered.

Background loops on startup and on a periodic schedule prune anything past
its retention window - operators don't need to run cleanup commands
manually. All retention values can be tuned at runtime via the Settings UI
or the corresponding API endpoint without a restart.

## Retention table

| Data class                       | Default retention | Configurable via                                              |
|----------------------------------|-------------------|---------------------------------------------------------------|
| Job history (completed jobs)     | 30 days           | `Settings > Authentication Provider > Job History Retention`  |
| Job schedule history (`job_schedule_runs`) | 30 days | The job history setting above, counted from when the start was decided; pruned with the jobs. The run whose job has not ended is kept |
| Fix matches and proposals (`fix_events`, `fix_proposals`) | 30 days | Job history retention. Pending proposals and matches still linked to the same open alert occurrence are kept. |
| Command runs and their output (`command_runs`, `command_run_hosts`, `command_run_outputs`) | 30 days | The job history setting above, counted from the start of the run; pruned with the jobs. Output is stored as the device printed it and masked on reading. A run made for an alert (`alert_id`) is deleted with the alert instead |
| State captures (`state_captures`, `state_capture_hosts`) | 30 days | The job history setting above, for those taken on demand. Those of a deployment are kept as long as the deployment and deleted with it |
| **Raw flow records**             | **48 hours**      | `Settings > NetFlow > Retention (hours)` / `retention_hours`  |
| Hourly flow summaries (the flow views past the raw records) | 90 days | `Settings > NetFlow > Summary retention (days)` / `summary_retention_days`; old `flow_summaries` rows drain at the same age |
| Config backups                   | 90 days           | `Settings > Config Backup`. A backup is stored when the configuration changed; the newest successful one older than that stays, as the one in force when the kept period starts |
| Monitoring poll history          | 30 days           | `Settings > Monitoring`. A poll's interface, VPN and route details are stored only on the newest poll and where they changed (`docs/monitoring.md`, "Rules worth knowing") |
| Monitoring alerts                | 90 days           | `Settings > Monitoring`. Resolved alerts are aged by when they closed; open and held ones are kept. An alert's notes, notices, escalation steps and show command output are removed with it |
| Design check results (`design_check_results`) | Newest only | One row per check and subject (a link, a pair, a set of devices), replaced at each run; deleted with the check. A subject that differed and is no longer reported is kept as not read for 7 days |
| Design check history (`design_check_history`) | 30 days | `Settings > Monitoring` (`retention_days`), after the stretch ended; pruned by the monitoring retention pass. One row per stretch of time a subject held one result; the stretch a subject is in now is kept whatever its age. Deleted with the check |
| Design check suggestions decided on (`design_check_suggestions`) | Kept | One row per suggestion someone accepted or rejected. A rejected one is kept until it is taken off the rejected list; an accepted one is deleted with its check. Suggestions themselves are worked out at each request and not stored |
| Running state check results (`running_check_results`) | Newest only | One row per check and device, replaced at each run; deleted with the check or the device. The output of the device is not stored |
| Interface error/discard events   | 90 days           | `Settings > Monitoring`                                       |
| Interface time-series counters (`interface_ts`) and their 30-minute rollups | 35 days | `Settings > Monitoring > Interface history > Per-poll samples (days)` (`interface_detail_retention_days`, 7 to 365); the default is a few days longer than a 31-day billing period (`docs/reports.md`, "How the figures are computed"). Day partitions past it are dropped whole |
| Interface hourly history (`interface_ts_tiers`, tier `hourly`) | 60 days | `Settings > Monitoring > Interface history > Hourly history (days)` (`interface_hourly_retention_days`, 7 to 1095). Average, peak and 95th percentile per interface and hour; deleted with their host |
| Interface daily history (`interface_ts_tiers`, tier `daily`) | 400 days | `Settings > Monitoring > Interface history > Daily history (days)` (`interface_daily_retention_days`, 30 to 3650). As the hourly history, per UTC day |
| SLA / latency probe metrics      | 90 days           | `Settings > Monitoring`                                       |
| Route snapshots                  | 30 days           | `Settings > Monitoring`                                       |
| Route changes (`route_changes`)  | 30 days           | `Settings > Monitoring` (`retention_days`); pruned by the monitoring retention pass. One row per prefix added, withdrawn or changed between two route table reads of a host (VRF, prefix, protocol, next hops, distance and metric before and after; at most 5000 per read); deleted with their host. The current table is the host's newest route snapshot. Watched prefixes (`route_watches`) stay until removed and go with their host or group. See `docs/monitoring.md#route-table-monitoring` |
| DHCP pool samples (`dhcp_pool_samples`) | 30 days | `Settings > Monitoring` (`retention_days`); pruned by the monitoring retention pass. One row per read of a pool: its size and used addresses; deleted with their pool. The pool's current state (`dhcp_pools`) stays while its source reports it and goes with its inventory host or IPAM DHCP server. See `docs/monitoring.md#dhcp-pool-utilization` |
| Wireless AP samples (`wireless_ap_samples`) | 30 days | `Settings > Monitoring` (`retention_days`); pruned by the monitoring retention pass. One row per read of an access point: its client count and radios (band, channel, utilization, clients). The AP's state changes (`wireless_ap_transitions`, its uptime and outages) are kept for `sla_retention_days` (400 days), and an AP no read has listed for `retention_days` (`wireless_aps`) is deleted with its history; all go with their controller host. See `docs/monitoring.md#wireless-access-points` |
| QoS class reads (`qos_snapshots`) | The newest read only | None. One row per host: its QoS classes with their rates at the last read (no history: the per-class history is metric samples and rollups, kept like every sample); replaced at each read, deleted when the host has no service policy, QoS monitoring is switched off, or the host is deleted. See `docs/monitoring.md#qos-policy-monitoring` |
| Monitoring sweeps (`poll_sweeps`) | 30 days | `Settings > Monitoring` (`retention_days`); pruned by the monitoring retention pass. One row per sweep: its duration and host counts (due, polled, failed, backed off, late, remote). Each background loop's last pass (`loop_heartbeats`, one row per loop) is overwritten, never aged. See `docs/monitoring.md#system-health-is-plexus-itself-keeping-up` |
| Path test runs (`path_test_runs`) | 30 days          | `Settings > Monitoring` (`retention_days`); pruned by the monitoring retention pass. One row per run with its hops (addresses, round trip times, loss, the inventory host of each address); deleted with their test. A test's settings, status and newest hops stay until it is deleted. See `docs/path-tests.md#retention` |
| Saved path runs (`saved_path_runs`) | 30 days        | `Settings > Monitoring` (`retention_days`), after the run's result was last seen; pruned by the monitoring retention pass. One row per result that differs from the run before, and per run as of a past date, with its hops (devices, addresses, the rules and routes hit). The expected and the newest run of each path stay; all go with their path. See `docs/path-trace.md#saved-paths` |
| Single point of failure runs (`single_point_runs`, `single_point_states`) | The newest 20 runs | None. One row per run of the check with its list; older runs go when a new one starts. `single_point_states` holds one row per device, link and circuit the check has judged (redundant or a single point, its open alert, who accepted it and why), replaced by each run; a row is deleted 7 days after the check stops listing it. See `docs/failure-simulation.md` |
| Route tables (`route_snapshots`) | 30 days           | `Settings > Monitoring` (`retention_days`); pruned by the monitoring retention pass. One row per change of a host's table; the newest row older than that stays, as the table in force when the kept period starts |
| Routing state (`routing_state_captures`) | 30 days     | `Settings > Monitoring` (`retention_days`); pruned by the monitoring retention pass. One row per change of a host's OSPF, BGP, gateway group, port channel, spanning tree or firewall pair state; the newest row of each kind older than that stays. |
| Certificate replacements (`tls_certificate_changes`) | 400 days, at most 10 per certificate | `Settings > Monitoring` (`sla_retention_days`); pruned by the monitoring retention pass, and the oldest beyond 10 of a certificate when a new replacement is recorded. Old and new fingerprint, end date and issuer of a certificate replaced on a port; deleted with their certificate. See `docs/certificate-monitoring.md#retention` |
| Certificates no longer served (`tls_certificates`, status `missing`) | 30 days after last seen | Fixed; pruned by the monitoring retention pass. The certificate inventory itself is current state (one row per checked port and per manual entry, public certificate fields only, never a key) and goes with its inventory host |
| Linux agent reports (`server_agents`) | Latest health and latest posture per enrolled host | Replaced on each accepted report; deleted on revocation or inventory host deletion. Agent metric samples and alerts use normal monitoring retention. Windows log events an agent sent are stored with the other events (`trap_syslog_events`, event retention); the agent's row keeps only where each log was read to. See `docs/linux-server-monitoring.md`. |
| Synthetic probe checks (`synthetic_probe_results`) | 30 days | `Settings > Monitoring` (`retention_days`); pruned by the monitoring retention pass. One row per check: status, latency, loss, a short detail (never a response body); deleted with their probe. See `docs/service-monitoring.md#retention` |
| Synthetic probe daily rollups (`synthetic_probe_daily`) | 400 days | `Settings > Monitoring` (`sla_retention_days`, 30 to 3650); pruned by the monitoring retention pass. Per probe and UTC day: checks, up checks, latency and loss sums |
| Service status periods (`service_status_history`) | 400 days | `Settings > Monitoring` (`sla_retention_days`); pruned by the monitoring retention pass. The open period of each service is kept; deleted with their service |
| Meraki alerts (resolved)         | 30 days           | `Settings > Monitoring` (`retention_days`); open alerts are kept |
| SNMP trap / syslog events        | 30 days           | `Settings > Monitoring > Syslog and trap retention (days)` (`event_retention_days`, 1 to 3650); pruned by the metrics retention pass. Each user's saved searches of Monitoring > Events (`event_saved_searches`: a name and the filters, no event content) stay until deleted and go with their user. See `docs/monitoring.md#events` |
| Availability transitions (`availability_transitions`) | 400 days | `Settings > Monitoring` (`sla_retention_days`, the SLA rollup retention, 30 to 3650); pruned by the monitoring retention pass. The newest transition of each host/entity is kept however old: it holds the current state |
| Host health changes (`host_health_transitions`) | 400 days | `Settings > Monitoring` (`sla_retention_days`); pruned by the monitoring retention pass. One row per change of a polled host's health state, with its top reason then (message, metric, value). The newest change older than the limit is kept per host: it holds the state the kept time starts with. Deleted with the host. See `docs/monitoring.md#health-reasons` |
| Source status reads (`source_status_reads`) | The last read only | None. One row per topology source: when its last status read ran and last worked, its error, the warnings of refused calls and how many entities it read and changed; no vendor data (the states go to the availability tracker). Deleted with its source (`docs/monitoring.md`, "Source status reads") |
| IP history (IPAM, closed rows)   | 365 days          | Fixed; pruned by the monitoring retention pass (`routes.database.prune_ip_history`). Open rows (current assignments) are kept |
| Subnet utilization snapshots (`ipam_subnet_utilization`) | 365 days | Fixed; pruned by the monitoring retention pass (`routes.database.prune_subnet_utilization`), next to the closed IP history rows. Taken on a schedule (default every 24 hours: one row per subnet and VRF a day; `PUT /api/ipam/snapshot-config` `interval_hours`, 1 to 168) and when an admin asks |
| Discovery crawl finds (`discovery_crawl_finds`) | 30 days unseen, while to review | None. One row per address the CDP / LLDP crawl found outside the inventory (name, platform, the device and interface it was seen from). A find still to review is deleted when no crawl has seen it for 30 days or the inventory gains its address; added and dismissed finds stay until deleted with the database. See `docs/discovery.md#crawl-from-seed-devices` |
| Subnet fill alert levels (`ipam_subnet_alerts`) | While the alert is open | None. One row per IPAM subnet and VRF in a fill alert: its level, why, in-use percent and forecast days at the last snapshot pass; deleted when the alert resolves. See `docs/ipam.md#fill-alerts` |
| **Cloud flow records**           | **48 hours**      | Shares `flow_records` + NetFlow `retention_hours`; pruned by the cloud flow sync loop even when the NetFlow collector is disabled |
| **Cloud traffic metrics**        | **7 days (168h)** | `PUT /api/cloud/traffic-sync/config` `retention_hours`; pruned by the cloud traffic sync loop |
| Webhook delivery log (`webhook_deliveries`) | 30 days | `APP_WEBHOOK_DELIVERY_RETENTION_DAYS` (env, minimum 1); pruned hourly by the webhook dispatcher. Deleting a webhook deletes its log. See `docs/webhooks.md` |
| Per-object change log (`object_changes`) | 90 days | `Settings > System > Change log` / `change_log_retention_days` (1 to 3650); pruned hourly. See `docs/change-log.md` |
| ChatOps command log (`chatops_command_log`) | 90 days | Fixed; rows older than that are deleted as new commands are logged. See `docs/chatops.md` |
| SNMP trap receiver engine and SNMPv3 replay record (`snmp_local_engine`, `snmpv3_replay_state`) | Engine: one row, kept. Replay record: the 4096 most recently seen sender engines | None. The engine ID and boots counter must survive restarts (SNMPv3 informs). The replay record (per source address and sender engine ID: boots, engine time, when seen; no message content) is written at most once a minute and at shutdown, and older rows are deleted beyond the newest 4096. See `docs/snmp-traps.md` |
| Polled health check memory (`health_memory`) | While remembered: neighbors seen healthy 24 hours, HA units seen OK and cluster sizes 7 days after last seen; rows pending the two-poll rule and HA roles until they change; BGP peers seen established until the host is deleted; the last QoS read's counters and drop counts, and spanning tree change counters and storm counts, while the poll keeps them, and ignored and deleted at the first load after a start when older than three poll intervals | None. Per host: peers, neighbors and HA units seen working (name, when last seen), rows not healthy at the last poll, HA roles, QoS class counters (interface policy and class path, byte and packet counts) and spanning tree change counts; no device output. Written when it changes (last seen at most once an hour), expired rows deleted when the poll forgets them or at the first load after a start; deleted with the host. See `docs/monitoring.md#bgp-peers-and-ospf-neighbors` |
| Critical interface flags (`critical_interfaces`) | As long as the host | None. Per host: the interface names an operator flagged as critical, who flagged them and when; no device output. A flag removed through the API is deleted at once; all are deleted with the host. See `docs/monitoring.md#critical-interfaces-and-per-interface-rules` |
| Known MAC addresses (`mac_known_addresses`) | Kept; not pruned automatically | None. One row per MAC address, switch (or Meraki network) and VLAN with the time it was first seen: how the new-address rules know an address. Deleted with the inventory host or the Meraki organization. Watched addresses (`mac_watches`) and new-address rules (`mac_new_rules`) stay until removed; the first read and last use of each switch port (`switch_port_use`, one row per port) go with their host. See `docs/network-tools.md#new-addresses` |
| Hardware components and their history (`hardware_components`, `hardware_component_events`, `hardware_collection_state`) | Kept; not pruned automatically | None. A host's components (present, missing and removed) and its collection state are deleted with the host; its history events are kept after the host is deleted (host link cleared, hostname kept) so a serial can still be traced. See `docs/hardware-inventory.md` |

Minimums are enforced at the API layer (e.g. job history can't go below
30 days). Increase a value freely; the next cleanup pass will simply
keep more rows.

## NetFlow / sFlow / IPFIX

The flow collector writes these tables:

- **`flow_records`** - one row per decoded flow record (NetFlow v5/v9,
  IPFIX, or sFlow sample). High write volume. Default retention is
  **48 hours**.
- **`flow_hourly`** - per exporter and hour, the 50 busiest groups of
  each flow view (talkers, applications, conversations, DSCP, AS,
  interfaces, total). Kept **90 days** (`summary_retention_days`).
- **`flow_applications`** (names exporters sent), **`flow_app_definitions`**
  and **`flow_alert_rules`** - small; kept until removed.
- **`flow_summaries`** - hourly global top-50 lists an older release
  wrote. Nothing writes or reads them now; old rows are deleted at
  `summary_retention_days`.

The upkeep loop runs hourly while the collector is enabled. Each cycle it:

1. Re-reads the exporter cache.
2. Writes the `flow_hourly` rows of the hours that ended since the last
   cycle (back to `retention_hours`).
3. Deletes `flow_records` older than `retention_hours`.
4. Deletes `flow_hourly` and `flow_summaries` rows older than
   `summary_retention_days`.

The flow views (Traffic Analysis, a device's Flow tab) aggregate
`flow_records` directly, one pass per view, for a window within
`retention_hours`, and `flow_hourly` past it (see
`docs/flow-collector.md#retention`).

If you need longer raw-flow retention (e.g. for security forensics) you
can bump `retention_hours` - flow record rows are small but volume scales
linearly with traffic and exporter sampling rate, so size the underlying
DB volume (`plexus-postgres`) accordingly.

### Tuning at runtime

UI: `Settings > NetFlow`. The page exposes `Retention (hours)` and
`Summary retention (days)` alongside the enable toggle. Saving rebinds
the listeners only if `enabled` / `netflow_port` / `sflow_port` changed -
retention adjustments take effect on the next cleanup pass without
disrupting collection.

API:

```bash
curl -X PUT http://localhost:8080/api/admin/flows/config \
  -H "Content-Type: application/json" \
  -d '{
        "enabled": true,
        "retention_hours": 168,
        "summary_retention_days": 90
      }'
```

The persisted config lives in `auth_settings("flow_collector")`. On first
boot only, that row is seeded from the legacy `APP_NETFLOW_*` env vars;
after that the database row is authoritative and env-var changes are
ignored.

## Sample tables

The three tables that take the most rows are stored so they stay small and
fast to range-scan:

- **`metric_samples`** (every poll's metric values, kept **48 hours**) and
  **`interface_ts`** (per-poll interface counters and rates, kept
  **35 days** by default, the `interface_detail_retention_days` setting)
  store `sampled_at` as `TIMESTAMPTZ` (8 bytes in the row and
  in each of their time indexes, instead of about 29 as text). The
  application reads and writes it as the same UTC text as before
  (`2026-01-02 03:04:05.123456+00`).
- All three, with **`flow_records`**, use a 64-bit `id`; the flow byte,
  packet, AS and interface columns are 64-bit too. Flow times stay text.

The other tables that take a row per poll or per event (trap and syslog
events, monitoring polls and alerts, the audit log, job events, MAC, ARP and
interface history and the rest listed in `netcontrol/key_widening.py`) use a
64-bit `id` too, since migration 0177: a 32-bit key runs out after about
2.1 billion inserts in a table's life, whatever retention deletes. See
[DEPLOYMENT.md](deploy/DEPLOYMENT.md), "Upgrading to the release with
migration 0177".

Retention deletes on these tables run in chunks through the time index
(`idx_metric_samples_sampled_at`, `idx_interface_ts_sampled_at`,
`idx_flow_received`).

**`interface_ts` is partitioned by day** (migration 0200): one partition
per UTC day (`interface_ts_pYYYYMMDD`), created from the first day of the
retention to three days ahead, and `interface_ts_default` for a row no day
partition holds. Its key is `(id, sampled_at)`. Retention drops each day
partition that ended before the cutoff; only the day that holds the cutoff
and the default partition are deleted row by row. Creating or dropping a
partition waits at most two seconds for the table lock and is retried on
the next pass otherwise. The upgrade to migration 0200 swaps the table the
way migration 0144 did (below): the old one is renamed
`interface_ts_pre0144` and its rows move into the partitioned table in the
background, so the startup takes moments whatever the table size.

**Upgrading from a release before migration 0144.** The migration does not
rewrite the tables at startup: it renames each one to `<table>_pre0144`
(keeping only its primary key) and creates the new table in its place, so
it takes moments whatever the table size. A background task then moves the
old rows into the new table in batches of 5,000, newest first, keeping
their ids; rows already past their retention, or whose time is not a
timestamp, are deleted instead. Each old table is dropped when it is empty.
Until then:

- charts, tables and reports show the history moved so far (the most
  recent arrives within the first seconds);
- the hourly and daily rollups, metric baselines, billing periods and
  scheduled interface reports, which store what they compute once, wait for
  the windows that start before the upgrade; the rollups of the hour and
  day of the upgrade are written when the move finishes. Generating a
  billing period meanwhile answers 503;
- disk use peaks near the old plus the new size of each table, and falls
  back when the old table is dropped.

The move resumes after a restart. The log lines are `sample history:
moving the rows of ...` at the start, `sample history: still moving: ...`
once a minute, and `sample history: <table> done: N rows moved, M past
retention or unreadable dropped; old table removed` at the end of each
table.

**Interface rollups.** `interface_ts_rollups` (migration 0146) holds one
row per host, interface and 30-minute bucket of `interface_ts`: the sample
count, the highest counter readings, and the count, average and maximum of
each rate and of utilization. The 7 d and 30 d interface charts read it for
the buckets it covers and raw rows for the rest, so they show the same
values as before. It is kept as long as the raw rows (**35 days**) and is
pruned in the same metrics retention pass; deleting a host deletes its
rollups. The metrics engine writes each bucket about five minutes after it
closes. After an upgrade it backfills the stored history in the
background, newest first, in two-hour steps for up to ten seconds a minute
(the charts read raw rows until it is done); the backfill resumes after a
restart and does not roll up a bucket older than the 0144 swap while that
history is still moving.

**Interface tiers.** `interface_ts_tiers` (migration 0200) holds one row
per tier (`hourly`, `daily`), host, interface and bucket: the sample count
and, for the in rate, the out rate and utilization, the count of samples
that had it, its average, maximum and 95th percentile
(`percentile_cont(0.95)` of the samples). `interface_ts_tier_coverage`
records how far each tier is written. The metrics engine writes a bucket
about five minutes after it closes, from the raw samples; after an upgrade
it starts at the oldest kept samples once the history move has finished and
works forward for up to ten seconds a minute. Each tier is pruned in the
metrics retention pass by its setting; deleting a host deletes its rows.

## Cloud visibility data

Cloud flow-log pulls (AWS CloudWatch Logs, Azure NSG blobs, GCP Cloud
Logging) land in the shared **`flow_records`** table and follow the same
NetFlow `retention_hours` value. The cloud flow sync loop runs the cleanup
itself each cycle, so retention applies even on cloud-only deployments
where the NetFlow collector is disabled.

Cloud traffic metrics (CloudWatch / Azure Monitor / Cloud Monitoring
samples) live in **`cloud_traffic_metrics`** with a default retention of
**168 hours (7 days)**, tunable 1-8760 via `retention_hours` on
`PUT /api/cloud/traffic-sync/config`. Ingestion is idempotent (unique
sample-identity index), so overlapping pull windows don't inflate storage.

Topology snapshots (`cloud_resources`, `cloud_connections`,
`cloud_policy_rules`, `cloud_hybrid_links`) are replaced wholesale on each
successful discovery and are small; they have no time-based retention.

## Job history

Completed jobs (`success` or `failed`) older than the configured retention
are deleted automatically. Running jobs are never touched. Cleanup runs
at startup and on a periodic timer.

Minimum retention: **30 days**. The Settings UI clamps anything lower to
30 before saving.

## Backups, monitoring, IPAM history

These follow the same shape: a background cleanup task runs periodically
and deletes rows older than the retention window. Defaults are listed in
the table above. The monitoring retention pass is its own background job
(`monitoring_retention`, apart from the poll sweep): five minutes after
start, then every `retention_interval_seconds` (an hour), one app process
per interval when several share the database; each table is pruned on its
own, so one failed delete does not stop the others. All are tunable from the Settings UI under the relevant
section (Monitoring, Config Backup, etc.).

## Encryption-at-rest considerations

Retention controls how long data lives in the database. Some of that data
is sensitive - credentials are AES-256-GCM encrypted in the `credentials`
table, but other tables (config backups, syslog events) may contain
hostnames, interface names, neighbor IPs, and free-text command output.
Disk-level encryption (LUKS, BitLocker, cloud-volume KMS) is recommended
for production deployments; Plexus itself doesn't encrypt the PostgreSQL
volume.
