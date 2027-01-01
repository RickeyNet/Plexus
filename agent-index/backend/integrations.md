# Vendor integrations (`netcontrol/integrations/`)

Read this when you touch a vendor API integration (Meraki, Cato, Cisco FDM/FMC,
Panorama, Appgate, OPNsense, AWS, Azure, GCP), topology snapshots, the topology
availability tracker, software/CVE tracking, vendor alert feeds, or when a change
must satisfy the Vendor Monitoring Parity Standard. Per-file one-liners:
[../generated/backend-files/](../generated/backend-files/README.md); routes and gates in
[../generated/api-routes/](../generated/api-routes/README.md); tables in
[../generated/db-tables.md](../generated/db-tables.md). No `generated/`? Run `python tools/build_agent_index.py`.

## Key files

| Concern | File / symbol |
|---|---|
| Source CRUD, build job, scheduled collection, snapshot store, sample data, `/api/sources/*`, `/api/topology/path` | `netcontrol/routes/meraki_topology.py` (`_run_build`, `_store_snapshot`, `_SNAPSHOT_BUILDERS`, `CLOUDS`, `_availability_changed`, `cloud_availability_changed`, `run_scheduled_collections`) |
| Merge snapshots into the one `/api/topology` graph | `netcontrol/integrations/meraki/unified.py` (`merge_meraki_into_graph`), `netcontrol/routes/topology.py` |
| Shared snapshot format (reference normaliser) | `netcontrol/integrations/meraki/normalize.py` (`build_snapshot`, `status_snapshot`, `_STATUS_RANK`, `_UPLINK_STATUS`) |
| A site's WAN facts as one vendor-neutral record (uplinks, ISP, ASN, loss, latency, tunnels, address) | `netcontrol/wan_facts.py`; readers of a stored snapshot: `netcontrol/integrations/meraki/wan_facts.py`, `netcontrol/integrations/cato/wan_facts.py` and `netcontrol/integrations/opnsense/wan_facts.py` (`read_sites_wan_facts`) |
| The likely cause of a site's lost connectivity, with a confidence and the evidence (pure; reads only the WAN record) | `netcontrol/outage_cause.py` (`likely_cause`) |
| The cause a site or uplink down alert carries (which providers have a reader, time budget, never raises) | `netcontrol/alert_outage_cause.py` (`causes`), asked by the availability tracker; stored in `monitoring_alerts.outage_cause`, shown in notices by `outage_cause_of` (`netcontrol/routes/notification_channels.py`) |
| The cause decided again once a site, device or WAN uplink is back (UPS on-battery and device restart alerts of the hosts at the site; no notice) | `netcontrol/outage_review.py` (`review`, called by the tracker), rules in `later_cause` (`netcontrol/outage_cause.py`), `routes/db/outage_review.py` |
| The cause on the host down alert of an inventory host (dark Geolocation site, circuit ISPs, UPS alerts) | `netcontrol/host_outage_cause.py` (`causes`, `refresh`, called by the host down sweep in `netcontrol/routes/monitoring.py`), `netcontrol/inventory_sites.py` (which hosts make a site, when it is dark, its circuits as WAN links), `routes/db/inventory_sites.py`; re-check: `review_hosts` in `netcontrol/outage_review.py` |
| Regional ISP outage: sites of every source on one ISP in one area | `netcontrol/regional_outage.py` (`regional_outages`, pure: thresholds, ISP and area matching, lost contact), `netcontrol/site_wan_links.py` (keeps each link's ISP and position in `site_wan_links`, updates open alerts; called by the tracker), `routes/db/site_wan_links.py` |
| Status vocabulary -> up/degraded/down/unknown | `netcontrol/integrations/availability.py` (`extract_entity_states`, `NODE_STATES`, `EDGE_STATES`, `METRIC_KEYS`, `_SITE_PROVIDERS`, `_edge_type`) |
| Availability tracker (transitions, alerts, mutes) | `netcontrol/routes/topology_availability.py` (`record_snapshot_states`, `deliver_alert`), `routes/db/topology_availability.py` |
| Topology SLA targets | `netcontrol/routes/topology_sla.py` (`evaluate_topology_sla_targets`) |
| Down root cause of API entities | `netcontrol/routes/entity_root_cause.py`, `netcontrol/integrations/entity_dependencies.py` |
| Status-only reads between collections | `netcontrol/routes/source_status.py`, `netcontrol/routes/cloud_status.py`, `routes/db/source_status.py` |
| Cloud discovery (SDK calls) | `netcontrol/routes/cloud_collectors.py`, `netcontrol/routes/cloud_visibility.py`, `netcontrol/cloud_sdk.py` |
| Software tracker | `netcontrol/integrations/software/versions.py`, `netcontrol/routes/software.py`, `routes/db/software.py` |
| Advisory sources | `software/psirt.py` (Cisco openVuln), `netcontrol/routes/software_ghsa.py` (GitHub), `netcontrol/routes/opnsense_collection.py` (OPNsense audit), `software/cve_enrichment.py` + `netcontrol/routes/software_cve.py` (NVD/KEV), `integrations/os_cves/` (Linux packages, Windows Server builds), `software/lifecycle.py` + `netcontrol/routes/software_eol.py` (EoL) |
| Vendor alert feeds | `netcontrol/routes/vendor_alerts.py` (`FeedProvider`, `register`), `cato_alerts.py`, `aws_alerts.py`, `azure_alerts.py`, `cloud_alert_feeds.py`; Meraki is separate: `netcontrol/routes/meraki_alerts.py`; the Meraki alerts that explain a topology availability alert: `netcontrol/integrations/meraki/incident_match.py` (pure match), `netcontrol/routes/meraki_incident_evidence.py`; MR link/power diagnostics added to it: `netcontrol/integrations/meraki/wireless_diagnostics.py` (pure), `netcontrol/routes/meraki_wireless_diagnostics.py` (one cached paged Ethernet-status read per source); MT sensor reading, threshold and time from the Meraki alert itself: `netcontrol/integrations/meraki/sensor_diagnostics.py` (pure), `netcontrol/routes/meraki_sensor_diagnostics.py`; MS port diagnostics from the cached collection: `netcontrol/integrations/meraki/switch_diagnostics.py` (pure), `netcontrol/routes/meraki_switch_diagnostics.py`; MX/Z/MG WAN uplink and tunnel diagnostics from the cached collection: `netcontrol/integrations/meraki/wan_diagnostics.py` (pure), `netcontrol/routes/meraki_wan_diagnostics.py`; MV camera, Systems Manager and unknown-type fallback readings from the Meraki alert itself: `netcontrol/integrations/meraki/device_diagnostics.py` (pure), `netcontrol/routes/meraki_device_diagnostics.py` |
| Device import from a source | `netcontrol/integrations/inventory_import.py`, `netcontrol/routes/source_import.py` |
| Snapshot + source storage | `routes/db/meraki.py` (`meraki_orgs`, `meraki_topology_snapshots`; every provider, not only Meraki) |

## Package shape (verified)

| Package | client | collector | normalize | sample | Other |
|---|---|---|---|---|---|
| `meraki/` | `client.py` | `collector.py` (`collect_organization`, `read_statuses`) | yes (+`status_snapshot`) | yes | `forwarding.py` (path-trace schema), `enrich.py`, `unified.py`, `html_export.py`, `alerts.py`, `compliance.py`, `uplink_metrics.py`, `vpn_stats.py`, `floor_plans.py` (AP planner import reads: floor plans, AP positions, radios, the floor image download), `address_use.py` (online clients in an MX's client VPN pools, for the lease feed; not in the offline path tracer) |
| `cato/` | GraphQL `client.py` | yes (`read_sites`) | yes (+`status_snapshot`) | yes (`build_sample_raw`, feed events) | `events_feed.py`, `egress_check.py`, `shared_host_check.py`, `link_metrics.py`, `address_use.py` (addresses in use and the ranges they fill, as IPAM DHCP leases and scopes; stored by the lease feed, `netcontrol/routes/lease_feed.py`) |
| `fmc/`, `panorama/`, `appgate/` | yes | yes | yes | yes | `forwarding.py`, `address_use.py` (connected remote access users' tunnel addresses and the VPN pools they fill, for the lease feed) |
| `opnsense/` | yes | yes | yes | yes | `health.py` (poll metrics), `rules.py`, `filterlog.py`, `ids.py`, `certificates.py`, `ha.py` |
| `aws/`, `azure/`, `gcp/` | none (SDK calls live in `netcontrol/routes/cloud_collectors.py`) | `collect.py` reshapes SDK output | yes | yes (`build_sample` etc.) | `reachability.py` (path trace), `alerts.py` (AWS/Azure), `link_metrics.py` |
| `cisco_fdm/` | `FdmClient` | feeds the **inventory poll** (`monitoring._process_poll_result`), not a snapshot | yes | no | the odd one out |
| `vsphere/` | SOAP `client.py` (`VsphereClient`, `READ_METHODS`; certificate always checked) | `collector.py` (`collect_vsphere`: vCenter or one ESXi host, read part by part and page by page) | `source.py` `build_snapshot`: the inventory as read under `snapshot["inventory"]`, no nodes | yes (`build_sample_objects`, `build_sample_raw`) | a source (`provider` `vsphere`: `source.py` holds its options, CA check, failure messages and reasons; `collector.check_access` is the test; `org_id` pins the vCenter instance ID) whose collection is stored and mirrored as virtualization records (`records.py`: the pure mapping; `netcontrol/routes/virtualization.py` `sync_vsphere_virtual_machines`, called from `_store_snapshot`; records bound by `source_id`/`source_uid`, host placements in `cluster_host_sources`, migration 0277; tests `tests/test_vsphere_virtualization.py`) and tracked for availability and SLA (`availability.py`: the pure state rules of hosts, virtual machines, clusters and datastores, read by `extract_entity_states`; a switched-off machine or a host in maintenance mode is `unknown`, never `down`; tests `tests/test_vsphere_availability.py`) and measured (`perf.py` `collect_performance`: disk latency and traffic from the performance manager after `collect_vsphere`, never fatal; `metrics.py`: the pure values by metric name of each host, machine and datastore, `None` for one not read, and the built-in alert levels; `netcontrol/routes/entity_values.py` `record_vsphere_values`, called from `_store_snapshot`, stores them in `topology_entity_values` (raw, `retention_days`) and `topology_entity_value_daily` (`sla_retention_days`; migration 0278, both pruned by `purge_topology_entity_metrics`) and raises and resolves the built-in alerts and the alert rules on a `vsphere_*` metric; tests `tests/test_vsphere_values.py`) and drawn with the Hyper-V servers (`netcontrol/integrations/virtual_hosts.py`, read by `netcontrol/routes/virtual_topology.py`; tests `tests/test_virtual_hosts_topology.py`); tests `tests/test_vsphere_source.py`; design in `docs/superpowers/specs/2026-12-29-vsphere-hyper-v-collection-design.md`; tests `tests/test_vsphere_collection.py` |
| `hyperv/` | none: the Windows server agent pushes a `virtualization` report (`report.py`, strict; `deploy/windows/server-agent`) | - | no snapshot: `netcontrol/routes/server_agents.py` stores it (`routes/db/hyperv.py`, migration 0279) | yes (`sample.report`) | `records.py` (pure mapping); `netcontrol/routes/hyperv_virtualization.py` mirrors it as virtualization records under the vSphere rules, one record per machine GUID across servers (holder, move, `held`); run by `server_agent_loop` through `netcontrol/routes/hyperv_monitoring.py` `run_pass`, which then builds one inventory from every stored report (`availability.build_inventory`) and records it as provider `hyperv`, source 1 (`availability.py` states, `metrics.py` values and built-in alerts, judged by `entity_values.record_hyperv_values`) and gives Software Versions each server's Windows version (`tracked_devices`, platform `windows-server`); tests `tests/test_hyperv_virtualization.py`, `tests/test_hyperv_monitoring.py` |
| `bigip/` | iControl REST, token sign-in, TLS always checked | `collector.py` | `normalize.py`: appliance nodes, allow-listed data under `bigip`; `forwarding.py`: map and path trace (`tests/test_path_trace_bigip.py`); `availability.py`: HA links, services, counters and connections | `sample.build_sample_raw` | `source.py`: options, access check, failures; `org_id` pins the chassis after collection; `tests/test_bigip_source.py`, `tests/test_bigip_availability.py`; software tracker (version, advisory match, end-of-support entries): `tests/test_bigip_software.py` |
| `apc/`, `synology/` | SNMP readers used by the poll | - | - | - | see [monitoring.md](monitoring.md) |
| `apps/` | `base.AppMonitor` per app, `APPS` registry | - | - | yes | app probes (Home Assistant, Jellyfin) |
| `pathtrace/`, `software/`, `os_cves/` | engines, not vendors | | | | no `anyconnect/` package: legacy key `anyconnect` is read as `fmc` |

Shared helpers: `http_common.py`, `availability.py`, `traffic.py`,
`link_metrics.py`, `remote_users.py`, `cloud_services.py`, `cloud_alerts.py`,
`address_use.py` (the lease feed's pure part: VPN pool tables, remote user
leases, pool scopes),
`inventory_import.py`, `entity_dependencies.py`, `dhcp_pools.py`, `safe_xml.py`.

## Data flow: one collection

```
POST /api/sources/{id}/build | run_scheduled_collections (_source_collection_sync_loop)
  -> _run_build: decrypt key (db.get_meraki_org_api_key) -> _collect_<vendor>(client) -> raw dict
  -> builder = _SNAPSHOT_BUILDERS[provider]; snapshot = to_thread(builder, raw, inventory)
  -> enrich_snapshot (inventory match) ; OPNsense: opnsense_collection.after_collection ;
       lease_feed.after_collection (Cato, Appgate, FMC, Panorama, Meraki: each vendor's
         address_use.address_use -> leases + scopes of the source's collection-fed IPAM
         DHCP server, provider = topology provider key; record_server_scopes)
  -> _store_snapshot: apply_user_directory, record_collection_traffic,
       db.create_meraki_snapshot, prune (10 kept), invalidate topology cache,
       software.refresh_after_collection, _availability_changed:
         topology_availability.record_snapshot_states -> transitions, metrics, alerts, root cause
         dhcp_pools.record_snapshot_pools, wireless (Meraki), Cato egress / shared-host checks
       Meraki: _floor_plans_changed -> ap_planner.start_auto_sync (supervised task: re-imports
         the networks whose geo_ap_sources link has auto_sync on; never fails the collection)
Cloud: cloud discovery stored -> cloud_availability_changed(provider) -> builds the snapshot
  from stored cloud resources (CLOUDS entry, org_ref -1/-2/-3) -> same _availability_changed.
Between collections: source_status loop -> vendor status_snapshot(base, fresh) ->
  record_snapshot_states(..., status_read) (never stores a snapshot). Meraki, Cato, AWS, Azure only.
```

Snapshot contract (all providers): `schema`, `generated_at`, `org`, `summary`,
`collection.errors` (warnings -> build status `partial`), `sites[]`, `nodes[]`
(`id`, `kind`, `label`, `status` in the node vocabulary, `site`, `model`, `serial`,
`ip`, `sections` kv tables, `inventory.host_id`, `forwarding`, `metrics`,
`metric_samples`, `traffic`), `edges[]` (`a`, `b`, `kind`, `status`, `label`),
optional `services[]`, `certificates`. An edge with no `status` is structural:
not tracked.

## Software tracking

Recipe: [change-software-tracking](../../.claude/skills/change-software-tracking/SKILL.md).
Start from the Software tab or endpoint in the [feature lookup](../generated/feature-lookup.md).

- `PLATFORMS` in `versions.py`: one key per OS; `"psirt"` is the openVuln OSType or `None`.
- Inventory hosts: `classify_host(device_type, model, raw_version)` via `DEVICE_TYPE_PLATFORMS` then `_TEXT_PLATFORMS`.
- Snapshots: `snapshot_platform(provider, node)` + `snapshot_devices(snapshot, provider)`; version is read from a node kv row named in `VERSION_ROW_KEYS` (`Firmware`, `Software`, `Socket version`, `Version`). Device key `snapshot_device_key` = `<provider>:<org_ref>:<serial|node id>`.
- vSphere snapshots have no nodes: `vsphere_devices(snapshot)` reads `snapshot["inventory"]` (hosts' product, the vCenter's `about`), version `vsphere_version` = `<version>-<build>`, platforms `esxi` / `vcenter`, key `vsphere:<org_ref>:<host ref|server>`. End of general support per release: `VSPHERE_GENERAL_SUPPORT` in `lifecycle.py` (source `published`). No advisory sync (documented gap). A Hyper-V server has no snapshot either: `hyperv_monitoring.tracked_devices()` gives its Windows version (`windows_server_version`, key `hyperv:<host id>`, platform `windows-server`), end of extended support per build in `WINDOWS_SERVER_SUPPORT`.
- `refresh_software` (schedule, after each collection, Refresh button) -> `software_versions`, history, `find_advisory_matches` -> `software_alerts` -> notification channels (not `monitoring_alerts`).
- Advisory specs use `version_matches` grammar (`<17.6.5`, `17.9.*`, `*` alone = every version); validate with `validate_version_spec`.
- Catalogue entries have a `kind` (`advisory` or `field-notice`, `ADVISORY_KINDS`; field notices are manual/import only, `normalize_field_notice_id`) and `bug_ids` (`normalize_bug_id(s)`; PSIRT `bugIDs` merge across syncs). Overview search: `list_software_versions(search=..., match_advisories=True)` also finds devices by an open alert's advisory ID, CVE or bug ID, and `advisory_matches_search` narrows the catalogue; the default (MCP host filter) does not.

## Vendor Monitoring Parity Standard: checklist

Source: `AGENTS.md` "Vendor Monitoring Parity Standard"; per-vendor state:
`docs/vendor-monitoring-coverage.md` (never claim coverage the code lacks).

| Requirement | Where it is satisfied |
|---|---|
| Status vocabulary -> up/degraded/down/unknown | Normaliser emits node `status` in `_STATUS_RANK` words and edge status in `EDGE_STATES` words; extra entity kinds via `availability._edge_type`, `ha_entity_states`, `certificate_entity_states`, `services[]` |
| Persisted state, transitions, outages, uptime % | Automatic once the snapshot reaches `record_snapshot_states` (`topology_entity_state`, `topology_availability_transitions`, `topology_uptime`) |
| Latency/jitter/loss/traffic | Put `metrics` (`latency_ms`, `jitter_ms`, `loss_pct`, `in_bps`, `out_bps`), bucketed `metric_samples` (`link_metrics.edge_samples`) or a `traffic` block (`traffic.traffic_block`) on the node/edge |
| Server-side SLA into `monitoring_alerts` / channels | Automatic: SLA targets with `provider` -> `topology_sla`; add the provider to `_TOPOLOGY_PROVIDER_RE` in `netcontrol/routes/monitoring.py` and `PROVIDER_LABELS` in `topology_availability.py` |
| Faster-than-collection state | Optional: a `status_snapshot` + reader registered in `netcontrol/routes/source_status.py` |
| Version classifier | `PLATFORMS`, `snapshot_platform`, `snapshot_devices` provider allow-list in `versions.py` |
| Advisory source or documented gap | PSIRT key in `PLATFORMS`, a sync like `software_ghsa`, or a "Manual" row with reason in the coverage matrix |
| Vendor alert feed (optional) | `FeedProvider` registered with `vendor_alerts.register` (see `cato_alerts.py`) |
| Tests from `sample.py` | e.g. `tests/test_cato_topology.py` imports `cato.sample.build_sample_raw`; no SDK, no network |
| Docs | `docs/<vendor>-topology.md`, register in `netcontrol/docs_catalog.py`, coverage matrix row |

## Recipes: add a vendor, or a field to one

Steps: the `add-vendor-integration` skill (`.claude/skills/add-vendor-integration/SKILL.md`).

## Reuse, don't rewrite

- HTTP client plumbing: `integrations/http_common.py`; XML: `safe_xml.parse_xml`; outbound guard: `netcontrol/routes/net_guard.py`.
- Remote-user directories: `remote_users.apply_user_directory`; managed cloud services: `cloud_services.service_metadata` / `endpoint` / `service_sections`.
- Tunnel traffic: `traffic.traffic_block`; bucketed vendor history: `link_metrics`.
- Cloud alert keys and entity matching: `cloud_alerts.py`; feed sources: `cloud_alert_feeds.ScopeRun`.
- boto3 sessions: `netcontrol/cloud_sdk.build_boto3_session` / `aws_account` (cached).
- Alert delivery for non-host entities: `topology_availability.deliver_alert` (host alert or straight to channels).

## Gotchas

- Everything is "meraki"-named (`meraki_orgs`, `create_meraki_snapshot`, `MerakiOrgCreate`) but holds every provider; routes are `/api/sources/*`.
- `routes/db/topology.py` is NOT API snapshots: it holds SNMP neighbor links, interfaces, STP, config baselines/backups/drift, compliance, risk and deployments.
- Cloud snapshots are not stored per account: fixed `org_ref` `AWS_ORG_REF=-1`, `AZURE_ORG_REF=-2`, `GCP_ORG_REF=-3`, rebuilt from Cloud Visibility rows.
- A first-seen entity is a baseline (no alert). An entity down behind another down entity raises none (root cause).
- `record_snapshot_states` and the post-store hooks are best-effort: they log and never fail the build. Check logs, not job status.
- For availability ingestion, retention and alert dispatch, see [inventory and topology SLA workflows](monitoring.md#inventory-and-topology-sla-workflows).
- `snapshot_devices` returns nothing for AWS/Azure/GCP: clouds have no software tracking yet (documented gap).
- Status reads exist only for Meraki, Cato, AWS, Azure (`source_status.py`); GCP, FMC, Panorama, Appgate, OPNsense change state per collection only.
- `cisco_fdm` hosts are inventory hosts polled by `fdm_poll_loop`, not topology sources.
- Legacy provider key `anyconnect` is read as `fmc` (`LEGACY_PROVIDERS` and `provider_key` in
  `provider_keys.py`, which imports nothing; the source routes, device import, software tracker and
  unified topology read keys through it).

Related: [monitoring.md](monitoring.md), [other-subsystems.md](other-subsystems.md) (path trace),
[database.md](database.md), [../testing-and-ci.md](../testing-and-ci.md).
