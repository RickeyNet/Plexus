# Known issues

Known, unfixed bugs, gaps and stale docs. Check before reporting or
fixing a finding.
Delete an entry in the change that fixes it; add what you find and will not
fix. Security findings are tracked privately, not here.

`TODO.md` (roadmap) and `DONE.md` (history) list no bugs.

Path trace (Path Mode) entries are in
[known-issues-path-trace.md](known-issues-path-trace.md).

## Bugs and parity gaps

- Workflows: parts of the design
  (`docs/superpowers/specs/2026-12-30-workflows-design.md`) are not built.
  An approval step can be decided only through the API: the Approvals page
  does not list waiting steps (`GET /api/workflow-runs/approvals`), and
  workflows and runs have no page. The only notice a run sends is that an
  approval step waits; a held run and a run's end send none. A Python task
  declares no outputs, so a step
  passes on only `status`, `job_id` and the host counts. A step blocked
  because a required input has no value says `input_invalid`, not
  `input_missing`. The queue gaps of the next item hold for a run's jobs too:
  a second server that starts fails the first one's running jobs, which holds
  their runs as `interrupted` although the jobs are alive, and a run
  cancelled on one server does not stop a runner on the other.
- Job schedules: parts of the design
  (`docs/superpowers/specs/2026-12-29-job-schedules-design.md`) are not built.
  A running scheduled job has no runner token or heartbeat, so
  `reap_orphaned_running_jobs` fails it at any server's start like every job,
  and a second server that joins fails the first one's running jobs. The
  queue's capacity check is still per process. Pausing, editing or archiving
  a schedule, and disabling or deleting its creator, cancel no job already
  made (the start check in `netcontrol/job_schedule_guard.py` stops one of a
  disabled creator). A cancelled running job frees its schedule at once, not
  when its runner has stopped. A dynamic group is resolved when the start is
  decided and not compared again at job start.
- Arista EOS upgrades: Activate refuses every switch in an MLAG pair and every
  modular chassis (`upgrade_reload_blockers`), because the lines that show the
  MLAG reload delay and the supervisors are not confirmed. The pair order, the
  MLAG wait, `show mlag config-sanity`, `show mlag issu warnings` and Smart
  System Upgrade of the design are not built. Upload takes no vendor or
  optimized checksum.
- The state snapshot's Arista EOS switching readers
  (`netcontrol/device_state.py`) were written from documented column names and
  invented output, never a switch. An answer without the expected headings shows
  as not read; a different row layout under them would read as no items. Check
  each against a lab switch.

| Area | Issue | Where |
|------|-------|-------|
| Remote pollers | Central drops an interface's type (`if_type`) and its CRC, broadcast and multicast counters from a remote poller's result, so a remote-polled device shows no type, gets no rates for those counters, and the skip rule by type does not apply to it. | `_interface` in `netcontrol/remote_poller_protocol.py` |
| Down interfaces list | Each page load reads and classifies every down interface of every readable device, then cuts out one page. Not timed on a large network. | `list_rows` in `netcontrol/down_interfaces.py` |
| Outage cause (inventory hosts) | When more sites join a regional outage, the update of an open host down alert drops what outside outage sources had added to its cause. | `refresh` in `netcontrol/host_outage_cause.py` |
| Outage cause (repeat occurrence) | A new occurrence counted on an open alert that brings a cause replaces the stored one and does not keep the earlier one as `thought_at_the_time`. | `cause_json` update in `routes/db/monitoring.py` |
| Spanning tree scan | The topology STP scan walks devices in monitoring mode **Off** and raises alerts for them. Its root bridge alerts (type `anomaly`) are never resolved on their own, and setting **Off** leaves them open. | `_run_stp_discovery_once` and `_snmp_hosts` in `netcontrol/routes/topology.py` |
| Upgrades (Netgear) | A one-unit M4300 or M4350 that rejects `show switch` passes the after-reload member check (Verify, Check status); the reload is refused. | `upgrade_members_problem` in `netcontrol/drivers/netgear.py` |
| Upgrades (Junos) | With **Skip image checksum** on, **Check status** and **Activate** (not Transfer) accept any file of the package's name in `/var/tmp/`, even cut off; Check status can then mark Transfer done if the configuration check does not apply. | `_device_verify_prestage`, `_package_file_problem` in `netcontrol/routes/upgrades.py` |
| Upgrades | A failed or cut-off Transfer, or a cancel, loses why Activate or Verify failed. | `_start_device_phase` |
| Upgrades | On a platform with no install state (not `cisco_xe`, `nxos`, `arista_eos`, `aruba_aoscx` or `juniper_junos`), a device whose Activate was cut off after the reload, or whose state comparison failed, is marked verified without a passing comparison by a later Activate, Verify, Check status or Transfer that finds it on the target. | `_mark_device_on_target_version` callers in `netcontrol/routes/upgrades.py` |
| State captures | The AOS-CX readers were not checked on a lab switch: only the fan, PoE and spanning tree layouts come from published switch output; CDP, VRRP, power supplies, LAGs, VSF and VSX rest on documentation or invented output. Compare them with a real switch first (fan names vary by model). | `_cx_*` readers and `_fhrp` in `netcontrol/device_state.py` |
| Netgear | The route table reader keeps no port for a `directly connected, 0/11` route (the manual's form), nor for `via <address>, 0/1`, so a state capture misses a route moving ports | `netcontrol/integrations/pathtrace/route_tables.py` |
| Upgrades (AOS-Switch) | The image checks after Transfer and before Activate compare the `show flash` version with the image name's exactly. If `show flash` prints a release's letter suffix (not confirmed on a switch), a good copy of such a release is refused. | `upgrade_slot_problem` in `netcontrol/drivers/aruba.py`; the slot check in `netcontrol/routes/upgrades.py` |
| Upgrades | An NX-OS switch in ACI mode is not recognised as such. Texts marked Unconfirmed in `docs/superpowers/specs/2026-12-21-upgrade-cisco-nxos-design.md` were not checked on a lab switch. | `netcontrol/routes/upgrades.py`, `netcontrol/drivers/cisco_nxos.py` |
| Upgrades | On Cisco IOS-XR, Prestage's health check reads CPU and memory with IOS-XE commands (`show processes cpu`, `show platform resources`), so neither is judged; power supplies and fans are not read. | `netcontrol/routes/upgrades.py` (`_resource_use`, `_environment_problems`) |
| Software/CVE | `AGENTS.md` names native cloud findings feeds (AWS Inspector, Security Hub, Azure Defender for Cloud) as advisory sources; none is implemented. The coverage matrix lists the gap. | `docs/vendor-monitoring-coverage.md` |
| Settings | A non-admin who holds `credentials` sees the Secret variables section under Authentication, but its list call is admin only, so it shows "Failed to load secret variables: 403 Admin access required". Hide it from them. | `netcontrol/static/frontend/src/pages/Settings/DeviceCredentialsSections.tsx`, `netcontrol/routes/secret_variables.py` |
| Remote pollers | The central server drops a new poll result key not in `extra_result_keys()` or `_CORE_KEYS`: a trap for new metrics. | `netcontrol/remote_poller_protocol.py` |
| Monitoring | The app polls on one CPU core, and the default 60-second status poll shares one SNMP engine between its v1/v2c devices (SNMPv3 devices still build one each, 0.09 s of CPU), so with SNMPv3 a poll round takes over 5 minutes from about 300 to 400 devices up (500: 580 s; 1,000: over 30 minutes), and pages slow down. Until fixed: status poll off or rarer, or remote pollers. Figures: `agent-index/server-sizing.md`. | `read_status` in `netcontrol/status_poll.py`, `_poll_host_monitoring` in `netcontrol/routes/monitoring.py` |
| Logging | A 500 logs only `Unhandled error on <path>: <message>`; the traceback is a DEBUG line of `plexus.app`, which `configure_logging` sets to INFO with no setting to raise it, so installs never show the stack. | `unhandled_exception_handler` in `netcontrol/app.py`, `netcontrol/telemetry.py` |
| Cloud | Behind a firewall or proxy that inspects HTTPS, the AWS, Azure and GCP SDKs do not trust the CA certificates an administrator adds in `certs/trusted-ca/` or `deploy/build-ca/`: the entrypoint exports `SSL_CERT_FILE`, which `httpx` and Python's default TLS contexts read, while botocore and `requests` (Azure, google-auth) read `AWS_CA_BUNDLE` / `REQUESTS_CA_BUNDLE`, httplib2 and gRPC (GCP) their own settings. Cloud discovery then fails; the guide says to exempt those hosts. | `deploy/docker-entrypoint.sh`, `scripts/trusted_ca.py`, `deploy/FIREWALL.md` 7d |
| Cloud | Cloud account credentials that cannot be decrypted (database moved without its key file) are logged and read as empty, so discovery fails unexplained; sources explain it (`missing_source_api_key_reason`). | `_cloud_auth_decrypt` in `routes/db/cloud.py` |
| Virtualization | The cloud sync and the vSphere sync read a machine's origin once per pass: an edit a person saves between that read and the sync's write of the same machine can be overwritten by that pass (later passes keep it). The vSphere sync links a host to an inventory host by name or address only (the hardware UUID is collected but the inventory holds nothing to compare it with), and stores no current host, datastore or adapter state of a machine. | `netcontrol/routes/virtualization.py` `_sync_account`, `_vsphere_machines`, `netcontrol/integrations/vsphere/records.py` `match_inventory_host` |
| Monitoring | `vsphere_*` rules: hold counts are in memory (a restart recounts); **Test** reads no such value. | `entity_values.py` `_RULE_STATES` |
| DHCP | Adding, editing, deleting and manually syncing a DHCP server reads `session.get("username")`, but the session's key is `user`, so those audit entries name no user and a new server has no `created_by`. | `netcontrol/routes/dhcp.py` |
| IPAM | The snapshot of one subnet does not cap its `reserved` count at the BIGINT limit, so a range of 2**63 addresses or more would not store. | `_utilization_counts` in `routes/db/ipam.py` |
| IPAM | Next-IP reads pending holds of the exact subnet asked for only, so a request for a subnet and one for a subnet nested in it (a /24 and a /28 inside) can be given the same address until the first is committed. | `_pending_addresses` in `routes/db/ipam.py` |
| IPAM | An OPNsense firewall's WireGuard and IPsec mobile clients are not fed to IPAM as in use: WireGuard and IPsec mobile pools have no user list in what the collection reads, so their pools show no address in use from the firewall. OpenVPN clients are fed (the lease feed's `OPNSENSE`). | `netcontrol/integrations/opnsense/address_use.py`, `netcontrol/routes/lease_feed.py` |
| IPAM | The lease feed counts a VPN pool's use from the users the collection read: an Appgate user past `MAX_SESSION_DETAILS` (500) or whose access details were refused, and the users of an FMC headend that did not answer the command relay, count as free. Meraki marks no client as a client VPN client (taken by address and Online status); a GlobalProtect IPv6 virtual address is not read (none documented); a pool range two Meraki networks or GlobalProtect boxes list is one pool, the first one's. | `netcontrol/integrations/{appgate,fmc,panorama,meraki}/address_use.py`, `netcontrol/integrations/address_use.py` `vpn_pools` |
| IPAM | **Edit** on the built-in source cannot be saved: its provider (`plexus`) is not listed, so required **Provider** stays empty (the server also refuses `plexus` and an empty address). | `netcontrol/static/frontend/src/pages/Ipam/SourcesCard.tsx`, `IpamSourceModal.tsx` |
| IPAM | A cloud subnet's seen count is a lower bound: discovery stores no IPv6 address of an AWS network interface or a GCP instance, drops an Azure network interface that belongs to no VM (a scale set's), and an RDS, ElastiCache or OpenSearch endpoint is a DNS name only; the addresses a provider keeps in each subnet are not counted. Every IPAM read parses address-holding `cloud_resources` metadata: slow on a very large cloud. | `netcontrol/integrations/cloud_addresses.py`, the providers' `collect.py`, `routes/db/ipam.py` `_seen_filters` |
| IPAM | A demo source is never collected again, so its Meraki clients and cloud resources leave the 7-day seen window and its subnets read 0 seen until the sample is loaded again. | `_is_demo` in `netcontrol/routes/meraki_topology.py` |
| Sync | The sync framework keys IP addresses on the address alone, though Plexus allocates an address once per VRF (prefixes key on prefix and VRF): Plexus's side of an address in two VRFs is a duplicate key ("the first is used"), and a remote VRF change is applied as a new allocation in the new VRF, leaving the old one. | `OBJECT_SPECS["ip_addresses"]` in `netcontrol/sync/models.py` |
| Sign-in | A refused sign-in shows "401 Invalid username or password": the error body has no `detail` string, so the page uses the status-prefixed message. | `netcontrol/static/frontend/src/api/client.ts`, `netcontrol/static/frontend/src/pages/Login/Login.tsx` |
| UI | At 768 px and narrower only the menu button and sidebar can be tapped: the closed sidebar's invisible (`opacity: 0`) full-window backdrop takes every click. Fix: `pointer-events: none` until `visible`. | `.sidebar-backdrop` in `netcontrol/static/css/style.css`, `netcontrol/static/frontend/src/App.tsx` |
| AP planner | An import, a Sync and the imported network's settings accept a `fallback_floor_id` of another site (only its existence is checked), so the APs on no floor plan of one site can land on another site's floor. | `netcontrol/routes/geo_aps.py` |
| AP planner | A floor's main plan image changed by an import, a Sync, **Replace Image**, **Make Main** or the deletion of the main plan keeps the floor's previous pixel size (`image_width`, `image_height`) until someone with write access opens the floor in the planner; the anchor fit places APs by the old size meanwhile. | `save_floor_image` in `netcontrol/floor_images.py`, `_sync_floor_image` in `routes/db/geolocation.py` |
| Software | **Check connectivity** naming one connected Cato remote user traces from their device and VPN address, but the path step still names the typed source: the trace's note naming both is dropped. | `trace_summary` and `_path_stage` in `netcontrol/routes/software_connectivity.py` |
| HTML export | The bundled tidy layout script throws `process is not defined` when the file opens: Vite library mode leaves `process.env.NODE_ENV` in the React code pulled into the bundle, so the export cannot use that layout. | `netcontrol/static/frontend/vite.viewer.config.ts`, `src/pages/Topology/viewerLayout.ts` |
| Dashboards | Adding or editing a panel through the API (`POST`/`PUT /api/dashboards/{id}/panels`) does not check `chart_type`: an unknown type (`top_list` for `toplist`) is stored and shown as No data, and the dashboard's export then fails to import. The panel routes should use the file import's `CHART_TYPES`. | `netcontrol/routes/dashboards.py` |
| Dashboard | The new-interface headline counts devices by the dashboard's own CPU, memory, packet-loss and interface rules, but its Show devices button opens Monitoring's `problems=1` list, which counts hosts flagged by alerts, SLA, certificates, probes and services too, so it can list more devices. | `headline.ts`, `netcontrol/routes/monitoring.py` (`_flagged_hosts`) |
| Inventory | The group card cuts off its ⋯ menu when the group has few hosts (seen with none, at 1414px), so Edit and Delete are unreachable. | `netcontrol/static/frontend/src/pages/Inventory/` group card |
| Monitoring | The Rules tab (syslog and trap rules) scrolls the whole page sideways at 375px: the screen-reader-only Severity labels are absolutely positioned and `.table-scroll` is not positioned, so they escape its clipping. A global `position: relative` there would clip popovers in other tables, so fix it per table. | `netcontrol/static/css/style.css` `.table-scroll`, `netcontrol/static/frontend/src/pages/Monitoring/` rules tables |
| Monitoring | A manual certificate's Expires date (UTC midnight, shown in browser time) reads a day early west of UTC in the list and detail, not the edit form. | Certificates tab and certificate dialogs in `netcontrol/static/frontend/src/pages/Monitoring/` |
| Monitoring | Read-only `monitoring` users are offered two actions the server refuses (403): **+ New Target** under Configure > SLA Targets (only Evaluate Now is gated there, on the admin role) and the Cato checks' **Run Check** under Configure > Rules. | `netcontrol/static/frontend/src/pages/Monitoring/SlaTargetsTab.tsx`, `AlertFeedsTab.tsx` |
| Monitoring | An **Off** host keeps open poll alerts after a move into an **Off** mode group (move hosts, host form, bulk import), from a group set **Off** before closing was built, or raised by a late poll or a sweep the server stopped midway: only setting a mode closes them. | `routes/db/inventory.py` `move_hosts`, `routes/db/monitoring_modes.py` |
| Monitoring | Undoing one of the oldest kept alert changes while a new **Acknowledge all** or **Resolve all** changes the same alerts can deadlock, and one fails with a database error: the undo locks its change, then the alerts; the new change locks the alerts, then its prune deletes old changes. `_record_mode_change` in `routes/db/monitoring_modes.py` skips locked changes instead. | `record_bulk_change`, `_undo` in `routes/db/alert_changes.py` |
| Monitoring | A polled Cato Socket outage can raise a second alert beside `host_down`: the events feed's disconnect, if it arrives before a collection sees the site down, or the collection's own, if it runs before the host is reported down (a documented limit for every vendor) | `netcontrol/routes/vendor_alerts.py` `_raise`, `netcontrol/routes/entity_root_cause.py` `_down_hosts` |
| Upgrades | IOS XE Transfer counts a damaged or partial image on flash as already copied in its space check (1.1 instead of 2.2 times the size), then copies the image again, so a nearly full flash can run out during the copy or `install add`. Classic IOS compares the copy first. | `_device_transfer`, `_check_flash_space` in `netcontrol/routes/upgrades.py` |
| Monitoring | Restarts are told from uptime alone (the interface counter discontinuity time is not read), so a poll after one that reads 32-bit counters but no sysUpTime counts a drop as a wrap: a false spike. | `_process_poll_result` in `netcontrol/routes/monitoring.py` |

- **IOS-XR state parsers have not seen router output** (`netcontrol/device_state.py`,
  `_xr_*`, `_fhrp`, `_layer2_neighbors`, and `platform_nodes` / `redundancy_pairs`
  in `netcontrol/drivers/cisco_xr.py`): they follow Cisco's published samples only.
  Two layouts are unconfirmed and would silently drop a neighbor: a
  `show cdp neighbors` row that wraps before its Port ID, and a
  `show lldp neighbors` Device ID that fills its column and runs into Local Intf.
  Needs captures from a lab router.
- **IOS-XR upgrades cover part of their design**
  (`docs/superpowers/specs/2026-12-21-upgrade-cisco-iosxr-design.md`;
  `netcontrol/routes/upgrades.py`): several SDRs are not refused (`show sdr`
  lists nodes, not SDR names, so nothing read tells them apart), and optional
  packages a plain ISO lacks are a warning. No router output
  has been seen.
- **Down since** can be too old after an interface is monitored again: nothing is
  recorded while the polls leave it out, so one that came up and went down
  meanwhile keeps the earlier down transition (`_track_availability_from_poll`
  in `netcontrol/routes/monitoring.py`, `get_interface_down_since` in
  `routes/db/metrics.py`).

## CI gaps

| Issue | Where |
|-------|-------|
| A change to only `netcontrol/static/css/style.css` does not run the frontend job (the file sits outside the frontend folder). | `changes` job in `.github/workflows/ci.yml` |
| The CI Postgres image digest differs from the one pinned in `docker-compose.yml`. | `ci.yml` services vs `docker-compose.yml` |

## Stale docs and comments

| Issue | Where |
|-------|-------|
| Behind the changelog. | `RELEASE_NOTES.md` |