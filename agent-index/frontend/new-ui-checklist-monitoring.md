# New interface feature checklist: Observe, Monitoring and the device page

The Monitoring and device page rows of [new-ui-checklist.md](new-ui-checklist.md); the other Observe pages are in [new-ui-checklist-observe.md](new-ui-checklist-observe.md). Same row format and ticking rule.

## Observe

### Monitoring (`/monitoring/:tab?/:sub?`)

- [x] gate: the navigation entry needs any of `monitoring`, `graph-templates`; a tab shows only when its own feature allows it (with `graph-templates` alone: Configure > Graphs only). No page block of its own: an address typed without the feature shows no tab and the views load nothing (403)
- [x] link: page help "Real-Time Device Monitoring"
- [x] tab: Devices (default), needs `monitoring`
- [x] tab: Alerts, needs `monitoring`
- [x] tab: Events, needs `monitoring`
- [x] tab: Availability & SLA, needs `monitoring`
- [x] tab: Services, needs `monitoring`
- [x] tab: Capacity, needs `monitoring`
- [x] tab: Configure, shown when any of its sub-tabs is
- [x] link: the old paths /monitoring/routes, /rules, /suppressions and /oid-profiles open the matching view, and /graph-templates opens the Graphs tab
- [ ] gate: write actions on this page (Poll Now, Acknowledge, Resolve, rule, suppression, certificate and SLA target edits, the Cato checks' Run Check) need modify access to `monitoring`; probes, path tests, OID profiles, REST pollers, Evaluate Now and feed settings are admin only — seen with the seeded users `readonly` and `operator`: the server refuses every one (403), a read-only user is offered no Poll Now, Acknowledge, Resolve, rule, suppression or certificate edit, and a user with modify access is offered none of the admin-only ones; not working: a read-only user is still offered + New Target and Run Check ([known-issues.md](../known-issues.md))

#### Devices

- [x] tab: Devices (default), Wireless, Wireless clients, Certificates, each shown by its own gate
- [x] link: summary cards, and each device card or row opening its device page
- [x] filter: Search devices, Monitored by, Problems only, and the down filter chip (clear with ×)
- [x] action: Export CSV
- [x] action: Poll Now, with poll progress and Dismiss
- [ ] filter: Wireless Controller ("All controllers") and Search access points — not seen: the seeded database has no wireless controller or access point rows (the page shows its empty state)
- [ ] link: wireless controllers table and the access point table, each row with a history dialog — not seen: needs a wireless controller with access points
- [ ] dialog: access point history (period, state, uptime, clients, busiest radio) — not seen: needs a wireless controller with access points
- [ ] action: access point Forget, shown with modify access — not seen: needs a wireless controller with access points
- [ ] filter: Wireless clients search ("MAC, IP, name, AP…") — not seen: needs wireless client rows (Meraki wireless collection)
- [x] filter: Certificates search ("Host, name, issuer…")
- [x] action: + Add entry, and certificate Edit and Delete, shown with modify access
- [x] dialog: Add and Edit certificate entry (Name, Expires on, Inventory host, Where it lives, Common name, Issuer, Notes)
- [ ] dialog: certificate detail (facts, chain, changes) — facts seen for a manual entry; chain and changes not seen: need a certificate read by a poll

#### Alerts

- [x] link: Right now panel and the incidents panel (Open, Resolved)
- [x] filter: Search alerts, Source, severity, state, owner (Any owner, Owned by me, No owner)
- [x] filter: Show acknowledged alerts, Route churn, the device and subject chips with Show the alerts of every device and everything
- [x] action: Export CSV
- [x] action: Acknowledge, Resolve and the row checkbox for each alert, shown with modify access
- [ ] dialog: Acknowledge this page, Acknowledge all matching and Resolve selected alerts (confirmations) — Acknowledge this page and Resolve selected seen; Acknowledge all matching not seen: it shows only above 200 matching alerts
- [ ] link: row Details, Map, the incident link and the rule link — Details, Map and incident link seen; rule link not seen: needs an alert raised by a rule
- [ ] link: vendor feed and Cato check entries listed below the list (Meraki, Cato, AWS, Azure; Show resolved, Show muted, Clear filters) — not seen: no Meraki, Cato, AWS or Azure feed or check has data
- [x] link: alert page, see [Alert page](#alert-page-monitoringalertsalertid)
- [x] link: incident page, see [Incident page](#incident-page-monitoringincidentsincidentid)

#### Events

- [x] tab: Syslog & traps (default), Security (IDS)
- [x] filter: Severity, Type, Time range, From, To and Search ("Message, sender, OID…")
- [x] action: Export CSV
- [x] action: saved searches (pick one, Save current, delete a saved search)
- [x] link: event volume chart and top senders
- [ ] dialog: SNMP trap or Syslog message detail — syslog detail seen; trap detail not seen: no SNMP trap rows
- [ ] filter: Security Window, Severity, Action and Search — not seen: no security (IDS) events; only the empty state was seen
- [ ] action: Show newer and Show older — Newer and Older seen on the syslog list; the security list has no events
- [ ] dialog: security event detail — not seen: no security (IDS) events

#### Availability & SLA

- [x] tab: Devices (default), Integrations, SLA
- [x] filter: Devices period and Group ("All Groups"); Export CSV
- [x] link: summary cards, and a device row opening its outages and state changes with a Device page link
- [x] filter: Integrations Source, Organization, Type, State, Search and Show muted
- [x] dialog: tracked entity (state, facts, Mute and Unmute, SLA targets, outages, state changes, measurements, related alerts)
- [x] filter: SLA Period (7, 30, 90 or 365 days), Search devices; Export CSV
- [x] link: SLA status counts, daily charts (Uptime, Latency, Jitter, Packet Loss) and status changes
- [x] dialog: SLA Detail of a device, opened from an SLA row (daily charts, status changes)
- [x] dialog: Availability of a device (outages and state changes), opened from a Devices row

#### Services

- [x] tab: Services (default), Probes, Path tests
- [x] action: Evaluate now, admin only
- [x] action: + Add service, with modify access; service Edit and Delete
- [x] dialog: Add and Edit service (Name, Description, Enabled, uptime and latency targets and warnings, Window)
- [x] dialog: service detail (uptime, latency, loss, down, degraded, members)
- [x] action: + Add probe, admin only; probe Run now, Edit and Delete
- [x] dialog: Add and Edit probe (Name, Type, Target, Port, Application, credential, Inventory host, Interval, Timeout, Failures to alert, Severity, Latency warning, Test)
- [x] dialog: Probe results, with a trace from where the probe runs
- [x] action: + Add path test, admin only; path test Run now, Edit and Delete
- [x] dialog: Add and Edit path test (Name, Target, Inventory host, Protocol, Port, Max hops, Interval, Failures to alert, Latency warning)
- [x] dialog: Path test detail (runs, hops, draw on the map)
- [x] dialog: "Probe not found" and "Path test not found", a small dialog shown when a linked probe or path test no longer exists or is not visible (there is no "Service not found" dialog)
- [x] link: the "managed by administrators" note for other users

#### Capacity

- [x] filter: Metric, History (30 to 365 days), Group and Threshold
- [x] link: trend chart and the interface capacity estimates (Daily value, Threshold %)

#### Configure

- [x] tab: Rules (default), Suppressions, SLA Targets, OID Profiles (each needs `monitoring`), Graphs (needs `graph-templates`)
- [x] filter: Rules Kind (All kinds, Metric rules, Baseline rules, Running state checks, Design checks, Syslog rules, Trap rules, Vendor alert feeds) — the Design checks choice was not seen with the new interface on
- [x] action: + New Rule, Edit, Disable or Enable and Delete on a metric rule
- [x] dialog: Create and Edit Alert Rule (with Test rule over the last hours)
- [x] action: + New Baseline Rule, Edit, Disable or Enable and Delete
- [x] dialog: Create and Edit Baseline Rule
- [x] action: + New Check, Run now, Edit, Disable or Enable and Delete on a running state check; sign-in for a check needs modify access to `jobs`
- [x] dialog: Create and Edit Running State Check; check results — every device reads "NOT READ: no service credential"; a passing or failing result was not seen
- [ ] action: + New Check, Suggest Checks, Run now, Edit, Copy, Disable or Enable and Delete on a design check (with modify access to `monitoring` and no inventory group limit)
- [ ] dialog: Create and Edit Design Check (with the devices covered now); the results of a design check with its History and Exceptions views, Accept this failure and End; Suggested Design Checks with Accept selected, Reject selected and Offer again
- [x] action: + New Syslog Rule, Edit (not built-in), Disable or Enable and Delete
- [x] dialog: Create and Edit Syslog Rule (with Test Message)
- [x] action: Scope on a built-in syslog or trap rule, opens Scope and channels (shown with modify access)
- [x] dialog: Scope and channels (the device or group a built-in rule covers and the channels its alerts go to; Save Scope)
- [x] link: syslog from unknown sources, unmatched messages with Create rule, and the time window with Refresh
- [x] action: + New Trap Rule, Edit (not built-in), Disable or Enable and Delete
- [x] dialog: Create and Edit Trap Rule (with + Add Condition and Test Trap)
- [x] link: Vendor alert feeds: Meraki, Cato, AWS and Azure feed settings with Poll Now (admin only) and Cato checks with Run Check
- [x] action: + New Suppression, and Delete a suppression
- [x] dialog: Create Alert Suppression
- [x] action: + New Profile, and profile Edit and Delete, admin only
- [x] dialog: New and Edit OID Profile (Name, Vendor, Device Type, Assigned groups and devices, Description, Find an OID by name, OID Mappings)
- [x] filter: OID Profiles Vendor
- [x] link: Built-in Vendor OIDs table under OID Profiles (long OIDs wrap at phone width)
- [x] link: Syslog rules and SNMP trap rules tables (Patterns column stays readable)
- [x] link: MIBs panel (Upload a MIB file, delete a MIB) and OID walk (Device, OID or MIB object name, Max rows), admin only — walk rows not seen: the invented devices have SNMP off, so the walk answers "SNMP is not enabled for this host"
- [x] action: + New REST poller, Test, Edit and Delete, admin only
- [x] dialog: New and Edit REST poller (Name, Enabled, URL, Secret header, Secret, Timeout)
- [x] action: + New Target, and target Edit and Delete, admin only
- [x] dialog: New and Edit SLA Target (Name, Metric, Target, Warning, Window, Scope: Global, Group, Device or Integration)
- [x] link: Graphs sections Graph templates, Host templates and Graph trees, with help for each
- [x] action: + New Template, + New Host Template and + New Tree, with Edit on each
- [x] dialog: Graph template (detail, + Add Series, Edit Data Series), Host template and Graph tree (detail, + Add Node, Edit Node)

### Alert page (`/monitoring/alerts/:alertId`)

- [ ] action: Review a proposed fix and its dry run, approve or deny, read the outcome
- [x] action: Acknowledge
- [x] action: Suppress, opens Create Alert Suppression
- [x] action: Route history, opens the Route snapshots dialog
- [x] link: All alerts of this device
- [x] link: Compare metrics
- [x] link: Open device
- [x] link: Show on map
- [x] action: Handling: Take ownership
- [x] action: Handling: Assign to
- [x] action: Handling: Note
- [x] action: Handling: Resolve
- [x] link: what to check
- [x] action: show commands: Run Show Commands
- [x] action: show commands: View Output
- [x] dialog: Create Alert Suppression, opened by Suppress
- [x] dialog: Route snapshots, opened by Route history
- [x] dialog: "Alert not found" (page with Back to Alerts), shown when the alert is removed by retention or not visible to the user

### Incident page (`/monitoring/incidents/:incidentId`)

- [x] link: page titled with the incident, with All alerts
- [x] link: summary
- [x] link: Incident facts with the root cause device link
- [x] link: Alerts list with the device link of each alert
- [x] link: Alerts list with the alert page link of each alert
- [x] dialog: "Incident not found" (page with Back to Alerts), shown when the incident is removed by retention or not visible to the user

### Device page (`/devices/:hostId/:tab?`)

- [ ] gate: Overview shows server agent readings to administrators for enrolled hosts only
- [x] gate: no sidebar row or page block of its own; the metrics, polls, health and alerts it reads need `monitoring` and are refused without it, and Poll now needs modify access to `monitoring`
- [x] link: page help for each tab
- [x] link: back button ("Back to the previous page" or "Back to devices"); a bad id shows "Invalid host id" with Back to device list
- [x] filter: time range bar under the breadcrumb (1h, 6h, 24h, 7d, 30d, 90d, 365d, Custom), Compare with previous and the refresh button
- [ ] link: Subnet card (subnet link to IPAM, VRF badge, Utilization bar) and the Rack and cables section with Create components from device type — Subnet card and the Rack and cables section with Create components from device type (it answers "no device type") seen; the VRF badge not seen: no seeded host is in a VRF that holds a subnet
- [x] action: Poll now, shown only with modify access to `monitoring` and to the device
- [x] action: Compare metrics, shown with `monitoring`
- [x] action: Show on map, Trace from here and Trace to here, shown once the device has an address
- [ ] link: health header, info bar (Hostname, IP, Type, Liveness, CPU, Memory, Interfaces, Uptime, Last Poll), UPS and NAS status cards, IPAM context and IP Conflict badge — health header, info bar, UPS and NAS cards seen (the two cards on the seeded UPS and NAS devices, inv-ups-1 and inv-nas-1); IPAM context seen only as the Subnet card of the row above; IP Conflict badge not seen: it needs one address used by hosts in two inventory groups, and no seeded address is
- [ ] link: clusters, dependencies, DCIM, lifecycle, DHCP pools and wireless access points panels — not seen: the seeded database has no cluster, dependency, DCIM, lifecycle, DHCP pool or access point row for a device
- [x] tab: Overview (default)
- [x] tab: Interfaces
- [x] tab: Routes
- [x] tab: Flow, hidden when `traffic-analysis` is hidden
- [x] tab: Timeline
- [x] tab: Compliance
- [x] tab: Hardware
- [ ] link: Overview health line, charts (CPU, Memory, Response Time, Packet Loss; for a UPS Battery, Load, Runtime, Voltage, Frequency, Temperature), measured values, custom values, graph templates and poll history — health line, the four charts, measured values (IP SLA and sensors, seeded as samples), custom values (one seeded), poll history and the UPS charts seen; graph templates seen only as the empty state: no host template applies to a seeded device
- [x] link: Overview certificates section
- [ ] link: Interfaces table groups (Physical, VLANs, Port-Channels, Tunnels, Loopback / Management / Other) with search, trend, and an interface detail view with Close and Compare metrics — Physical group, search, interface detail with Close and Compare metrics seen; the VLANs, Port-Channels, Tunnels and Loopback groups and the trend line not seen: the seeded interfaces are all physical and have no traffic samples
- [x] action: Mark and Unmark critical interface, with modify access to `monitoring` and the device
- [x] action: Polling column of the interface tables (By rules / Always / Never, Bandwidth in and out in Mbit/s, Save per interface; left out and unreported interfaces stay listed), editable only with modify access to `monitoring` and the device
- [x] action: Mute / Unmute per interface row and for ticked rows (Never / By rules through the bulk choice), with Undo and Set to Always for one a rule still leaves out; same access as Polling
- [ ] action: IPsec peers Stop tracking, shown only with modify access to `monitoring` and the device — not seen: the seeded device has no IPsec peers
- [ ] link: Interfaces errors and QoS summary, interface addresses, IPsec peers, neighbors and circuits; BGP intent when the user can read routing — errors and QoS summary, interface addresses and the empty states of BGP intent and circuits seen; IPsec peers, neighbors, a QoS policy and a circuit not seen: no seeded rows
- [x] filter: Routes Filter, "Table now against" window and Show all prefixes
- [x] action: Routes watched prefixes (Add prefix, Remove, Save watches) for this device and its group, with modify access to `monitoring`
- [x] tab: Flow inner tabs Top Talkers, Applications, Conversations, Interfaces, Timeline, with Sources and Destinations in Top Sources
- [ ] filter: Flow views, window, Talker direction (Sources, Destinations) and interface — views, window and Talker direction seen; the interface filter (from the Interfaces view) not tried
- [x] filter: Timeline Kind (All, Alerts, Syslog, Changes, Up / down)
- [x] action: Timeline Correlate, opens the correlation dialog
- [x] link: Compliance results table (Profile, Status, Score, Scanned)
- [x] filter: Hardware Category and Filter components
- [ ] action: Refresh hardware, with modify access to `inventory`; Load more on changes — Refresh hardware seen: it answers "SNMP is not enabled for this host"; Load more on changes not seen: the device has one change
