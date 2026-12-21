# New interface feature checklist: Observe, Monitoring and the device page

The Monitoring and device page rows of [new-ui-checklist.md](new-ui-checklist.md); the other Observe pages are in [new-ui-checklist-observe.md](new-ui-checklist-observe.md). Same row format and ticking rule.

## Observe

### Monitoring (`/monitoring/:tab?/:sub?`)

- [ ] gate: needs any of `monitoring`, `graph-templates`; a tab shows only when its own feature allows it
- [ ] link: page help "Real-Time Device Monitoring"
- [x] tab: Devices (default), needs `monitoring`
- [x] tab: Alerts, needs `monitoring`
- [x] tab: Events, needs `monitoring`
- [x] tab: Availability & SLA, needs `monitoring`
- [x] tab: Services, needs `monitoring`
- [x] tab: Capacity, needs `monitoring`
- [x] tab: Configure, shown when any of its sub-tabs is
- [ ] link: the old paths /monitoring/routes, /rules, /suppressions and /oid-profiles open the matching view, and /graph-templates opens the Graphs tab
- [ ] gate: write actions on this page (Poll Now, Acknowledge, Resolve, rule, suppression and certificate edits) need modify access to `monitoring`; probes, path tests, OID profiles, SLA targets and feed settings are admin only

#### Devices

- [x] tab: Devices (default), Wireless, Wireless clients, Certificates, each shown by its own gate
- [ ] link: summary cards, and each device card or row opening its device page
- [ ] filter: Search devices, Monitored by, Problems only, and the down filter chip (clear with ×)
- [ ] action: Export CSV
- [x] action: Poll Now, with poll progress and Dismiss
- [ ] filter: Wireless Controller ("All controllers") and Search access points
- [ ] link: wireless controllers table and the access point table, each row with a history dialog
- [ ] dialog: access point history (period, state, uptime, clients, busiest radio)
- [ ] action: access point Forget, shown with modify access
- [ ] filter: Wireless clients search ("MAC, IP, name, AP…")
- [ ] filter: Certificates search ("Host, name, issuer…")
- [ ] action: + Add entry, and certificate Edit and Delete, shown with modify access
- [ ] dialog: Add and Edit certificate entry (Name, Expires on, Inventory host, Where it lives, Common name, Issuer, Notes)
- [ ] dialog: certificate detail (facts, chain, changes)

#### Alerts

- [x] link: Right now panel and the incidents panel (Open, Resolved)
- [ ] filter: Search alerts, Source, severity, state, owner (Any owner, Owned by me, No owner)
- [ ] filter: Show acknowledged alerts, Route churn, the device and subject chips with Show the alerts of every device and everything
- [ ] action: Export CSV
- [ ] action: Acknowledge, Resolve and the row checkbox for each alert, shown with modify access
- [ ] dialog: Acknowledge this page, Acknowledge all matching and Resolve selected alerts (confirmations)
- [ ] link: row Details, Map, the incident link and the rule link
- [ ] link: vendor feed and Cato check entries listed below the list (Meraki, Cato, AWS, Azure; Show resolved, Show muted, Clear filters)
- [ ] link: alert page, see [Alert page](#alert-page-monitoringalertsalertid)
- [ ] link: incident page, see [Incident page](#incident-page-monitoringincidentsincidentid)

#### Events

- [x] tab: Syslog & traps (default), Security (IDS)
- [ ] filter: Severity, Type, Time range, From, To and Search ("Message, sender, OID…")
- [ ] action: Export CSV
- [ ] action: saved searches (pick one, Save current, delete a saved search)
- [ ] link: event volume chart and top senders
- [ ] dialog: SNMP trap or Syslog message detail
- [ ] filter: Security Window, Severity, Action and Search
- [ ] action: Show newer and Show older
- [ ] dialog: security event detail

#### Availability & SLA

- [x] tab: Devices (default), Integrations, SLA
- [ ] filter: Devices period and Group ("All Groups"); Export CSV
- [ ] link: summary cards, and a device row opening its outages and state changes with a Device page link
- [ ] filter: Integrations Source, Organization, Type, State, Search and Show muted
- [ ] dialog: tracked entity (state, facts, Mute and Unmute, SLA targets, outages, state changes, measurements, related alerts)
- [ ] filter: SLA Period (7, 30, 90 or 365 days), Search devices; Export CSV
- [ ] link: SLA status counts, daily charts (Uptime, Latency, Jitter, Packet Loss) and status changes
- [ ] dialog: SLA Detail of a device, opened from an SLA row (daily charts, status changes)
- [ ] dialog: Availability of a device (outages and state changes), opened from a Devices row

#### Services

- [x] tab: Services (default), Probes, Path tests
- [ ] action: Evaluate now, admin only
- [ ] action: + Add service, with modify access; service Edit and Delete
- [ ] dialog: Add and Edit service (Name, Description, Enabled, uptime and latency targets and warnings, Window)
- [ ] dialog: service detail (uptime, latency, loss, down, degraded, members)
- [ ] action: + Add probe, admin only; probe Run now, Edit and Delete
- [ ] dialog: Add and Edit probe (Name, Type, Target, Port, Application, credential, Inventory host, Interval, Timeout, Failures to alert, Severity, Latency warning, Test)
- [ ] dialog: Probe results, with a trace from where the probe runs
- [ ] action: + Add path test, admin only; path test Run now, Edit and Delete
- [ ] dialog: Add and Edit path test (Name, Target, Inventory host, Protocol, Port, Max hops, Interval, Failures to alert, Latency warning)
- [ ] dialog: Path test detail (runs, hops, draw on the map)
- [ ] dialog: "Probe not found" and "Path test not found", a small dialog shown when a linked probe or path test no longer exists or is not visible (there is no "Service not found" dialog)
- [ ] link: the "managed by administrators" note for other users

#### Capacity

- [ ] filter: Metric, History (30 to 365 days), Group and Threshold
- [ ] link: trend chart and the interface capacity estimates (Daily value, Threshold %)

#### Configure

- [x] tab: Rules (default), Suppressions, SLA Targets, OID Profiles (each needs `monitoring`), Graphs (needs `graph-templates`)
- [x] filter: Rules Kind (All kinds, Metric rules, Baseline rules, Running state checks, Syslog rules, Trap rules, Vendor alert feeds)
- [ ] action: + New Rule, Edit, Disable or Enable and Delete on a metric rule
- [ ] dialog: Create and Edit Alert Rule (with Test rule over the last hours)
- [ ] action: + New Baseline Rule, Edit, Disable or Enable and Delete
- [ ] dialog: Create and Edit Baseline Rule
- [ ] action: + New Check, Run now, Edit, Disable or Enable and Delete on a running state check; sign-in for a check needs modify access to `jobs`
- [ ] dialog: Create and Edit Running State Check; check results
- [ ] action: + New Syslog Rule, Edit (not built-in), Disable or Enable and Delete
- [ ] dialog: Create and Edit Syslog Rule (with Test Message)
- [ ] action: Scope on a built-in syslog or trap rule, opens Scope and channels (shown with modify access)
- [ ] dialog: Scope and channels (the device or group a built-in rule covers and the channels its alerts go to; Save Scope)
- [ ] link: syslog from unknown sources, unmatched messages with Create rule, and the time window with Refresh
- [ ] action: + New Trap Rule, Edit (not built-in), Disable or Enable and Delete
- [ ] dialog: Create and Edit Trap Rule (with + Add Condition and Test Trap)
- [ ] link: Vendor alert feeds: Meraki, Cato, AWS and Azure feed settings with Poll Now (admin only) and Cato checks with Run Check
- [ ] action: + New Suppression, and Delete a suppression
- [ ] dialog: Create Alert Suppression
- [ ] action: + New Profile, and profile Edit and Delete, admin only
- [ ] dialog: New and Edit OID Profile (Name, Vendor, Device Type, Assigned groups and devices, Description, Find an OID by name, OID Mappings)
- [ ] filter: OID Profiles Vendor
- [x] link: Built-in Vendor OIDs table under OID Profiles (long OIDs wrap at phone width)
- [x] link: Syslog rules and SNMP trap rules tables (Patterns column stays readable)
- [ ] link: MIBs panel (Upload a MIB file, delete a MIB) and OID walk (Device, OID or MIB object name, Max rows), admin only
- [ ] action: + New REST poller, Test, Edit and Delete, admin only
- [ ] dialog: New and Edit REST poller (Name, Enabled, URL, Secret header, Secret, Timeout)
- [ ] action: + New Target, and target Edit and Delete, admin only
- [ ] dialog: New and Edit SLA Target (Name, Metric, Target, Warning, Window, Scope: Global, Group, Device or Integration)
- [ ] link: Graphs sections Graph templates, Host templates and Graph trees, with help for each
- [ ] action: + New Template, + New Host Template and + New Tree, with Edit on each
- [ ] dialog: Graph template (detail, + Add Series, Edit Data Series), Host template and Graph tree (detail, + Add Node, Edit Node)

### Alert page (`/monitoring/alerts/:alertId`)

- [ ] action: Acknowledge
- [ ] action: Suppress, opens Create Alert Suppression
- [ ] action: Route history, opens the Route snapshots dialog
- [ ] link: All alerts of this device
- [ ] link: Compare metrics
- [ ] link: Open device
- [ ] link: Show on map
- [ ] action: Handling: Take ownership
- [ ] action: Handling: Assign to
- [ ] action: Handling: Note
- [ ] action: Handling: Resolve
- [ ] link: what to check
- [ ] action: show commands: Run Show Commands
- [ ] action: show commands: View Output
- [ ] dialog: Create Alert Suppression, opened by Suppress
- [ ] dialog: Route snapshots, opened by Route history
- [ ] dialog: "Alert not found" (page with Back to Alerts), shown when the alert is removed by retention or not visible to the user

### Incident page (`/monitoring/incidents/:incidentId`)

- [ ] link: page titled with the incident, with All alerts
- [ ] link: summary
- [ ] link: Incident facts with the root cause device link
- [ ] link: Alerts list with the device link of each alert
- [ ] link: Alerts list with the alert page link of each alert
- [ ] dialog: "Incident not found" (page with Back to Alerts), shown when the incident is removed by retention or not visible to the user

### Device page (`/devices/:hostId/:tab?`)

- [ ] gate: no sidebar row or page block of its own; the metrics, polls, health and alerts it reads need `monitoring` and are refused without it, and Poll now needs modify access to `monitoring`
- [x] link: page help for each tab
- [ ] link: back button ("Back to the previous page" or "Back to devices"); a bad id shows "Invalid host id" with Back to device list
- [ ] filter: time range bar under the breadcrumb (1h, 6h, 24h, 7d, 30d, 90d, 365d, Custom), Compare with previous and the refresh button
- [ ] link: Subnet card (subnet link to IPAM, VRF badge, Utilization bar) and the Rack and cables section with Create components from device type
- [ ] action: Poll now, shown only with modify access to `monitoring` and to the device
- [ ] action: Compare metrics, shown with `monitoring`
- [ ] action: Show on map, Trace from here and Trace to here, shown once the device has an address
- [ ] link: health header, info bar (Hostname, IP, Type, Liveness, CPU, Memory, Interfaces, Uptime, Last Poll), UPS and NAS status cards, IPAM context and IP Conflict badge
- [ ] link: clusters, dependencies, DCIM, lifecycle, DHCP pools and wireless access points panels
- [x] tab: Overview (default)
- [x] tab: Interfaces
- [x] tab: Routes
- [x] tab: Flow, hidden when `traffic-analysis` is hidden
- [x] tab: Timeline
- [x] tab: Compliance
- [x] tab: Hardware
- [ ] link: Overview health line, charts (CPU, Memory, Response Time, Packet Loss; for a UPS Battery, Load, Runtime, Voltage, Frequency, Temperature), measured values, custom values, graph templates and poll history
- [ ] link: Overview certificates section
- [ ] link: Interfaces table groups (Physical, VLANs, Port-Channels, Tunnels, Loopback / Management / Other) with search, trend, and an interface detail view with Close and Compare metrics
- [ ] action: Mark and Unmark critical interface, with modify access to `monitoring` and the device
- [ ] action: Polling choices card (Monitored, Bandwidth in and out in Mbit/s per interface, Save per interface), editable only with modify access to `monitoring` and the device
- [ ] action: IPsec peers Stop tracking, shown only with modify access to `monitoring` and the device
- [ ] link: Interfaces errors and QoS summary, interface addresses, IPsec peers, neighbors and circuits; BGP intent when the user can read routing
- [ ] filter: Routes Filter, "Table now against" window and Show all prefixes
- [ ] action: Routes watched prefixes (Add prefix, Remove, Save watches) for this device and its group, with modify access to `monitoring`
- [ ] tab: Flow inner tabs Top Talkers, Applications, Conversations, Interfaces, Timeline, with Sources and Destinations in Top Sources
- [ ] filter: Flow views, window, Talker direction (Sources, Destinations) and interface
- [ ] filter: Timeline Kind (All, Alerts, Syslog, Changes, Up / down)
- [ ] action: Timeline Correlate, opens the correlation dialog
- [ ] link: Compliance results table (Profile, Status, Score, Scanned)
- [ ] filter: Hardware Category and Filter components
- [ ] action: Refresh hardware, with modify access to `inventory`; Load more on changes
