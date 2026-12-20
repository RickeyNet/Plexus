# New interface feature checklist: Observe

The Observe pages' rows of [new-ui-checklist.md](new-ui-checklist.md), split out to keep each guide under its size limit. Monitoring and the device page are in [new-ui-checklist-monitoring.md](new-ui-checklist-monitoring.md). Same row format and ticking rule.

## Observe

### Reports (`/reports/:tab?`)

- [ ] gate: needs `reports`
- [x] link: page help "Reports", and a help line for each tab
- [x] tab: Generate (default)
- [x] tab: History
- [x] tab: Schedules
- [x] tab: Bandwidth Billing
- [ ] filter: Generate Report Type (Availability, Compliance, Interface Utilization, SLA, Alerts, Capacity, Network Documentation), Group ("All Groups") and Days (hidden for Compliance and Network Documentation)
- [ ] action: Generate
- [ ] action: Export menu on a result (CSV; SVG, draw.io and PDF for Network Documentation)
- [ ] action: History CSV and Artifacts, shown for completed runs only
- [ ] dialog: Artifacts of a run (Download per file)
- [ ] action: New Schedule
- [ ] dialog: New and Edit Scheduled Report (Name, Report Type, Group, Days, Runs: every hour, day, week, month or Off)
- [ ] action: schedule Edit, Enable or Disable and Delete, shown to an admin or the user who saved it
- [ ] filter: Billing Customer ("All Customers")
- [ ] action: Billing Export CSV
- [ ] gate: Generate Billing and + New Circuit, and circuit Edit and Delete, need modify access to `reports`
- [ ] dialog: Generate 95th Percentile Billing (Circuit, Period Start, Period End)
- [ ] dialog: Create and Edit Billing Circuit (Circuit Name, Customer, Device, Interface Index and Name, Commit Rate, Burst Limit, Cost per Mbps, Currency, Billing Day, Billing Cycle, Enabled)
- [ ] dialog: Billing Period Detail (opened by View on a period)

### Top Lists (`/top-lists`)

- [x] gate: needs `dashboard`; without it the page says "You do not have access to this page"
- [x] link: page help "Top lists"
- [x] filter: Show (Top 5, 10, 20, 50, 100), kept in the address as `count`
- [x] filter: Period (last 1, 6 or 24 hours), kept in the address as `period`
- [x] link: Interfaces by utilization percent, Devices by packet loss, Flapping interfaces, Devices with the most alerts and Devices by response time, each with a device link on every row

### Compare Metrics (`/metric-compare`)

- [x] gate: needs `monitoring`; the entry is hidden without it, and the route itself is not blocked, so a typed address opens the page and its metric data is refused
- [x] link: page help "Compare metrics"
- [x] filter: shared time range bar (presets, Custom dates, Refresh), as on Dashboard and the device page
- [ ] filter: Device and Metric (CPU, Memory, Response time, Packet loss, and each interface's In, Out and Utilization)
- [ ] action: Add to chart, disabled at 12 series
- [ ] action: Remove a series by its chip
- [ ] filter: "Draw both units on one chart with a second axis", shown when two units can share
- [ ] link: charts per unit with synced cursor, event marks and chart download; the series live in the address as `s`

### Floor Plans (`/floor-plan/:tab?`)

- [ ] gate: needs `floor-plan`; the route itself is not blocked, so the page opens from a typed address and the floor plan and site data it reads (`/api/geo`) is refused without the feature; adding or changing sites, floors, plans and pins needs modify access to `floor-plan`
- [x] link: page help "Place Devices on Floor Plans"
- [x] tab: Floor plans (default)
- [x] tab: Site map
- [x] action: + Add Site, opens the Add Site dialog
- [ ] action: Refresh
- [x] dialog: Add Site (Name, Address, Latitude, Longitude, Region, Status, Facility, Time zone)
- [ ] link: site list with floor, pinned, host and status counts; picking a site lists its floors
- [ ] action: + Add Floor and Upload Floor Plans
- [ ] action: Edit Floor and Delete Floor (with confirmation)
- [ ] dialog: Add Floor and Edit Floor (Floor Name, Floor Number)
- [ ] dialog: Upload Floor Plans (several image files; failed files listed)
- [ ] link: plan strip of a floor's plans, the main plan marked
- [ ] action: plan Rename, Replace Image, Make Main and Delete Plan
- [ ] dialog: Rename Plan and Replace Image
- [ ] action: Edit pins toggle; drag a listed device onto the plan, drag a pin to move it
- [ ] link: UNPLACED DEVICES list
- [ ] link: Site map, a world map of sites coloured by health with "On the map" and "Not on the map" lists; a marker or name opens Flagged devices
- [ ] dialog: Flagged devices of a site, each device linking to its page

### Network Tools (`/network-tools/:tab?/:sub?`)

- [ ] gate: needs any of `mac-tracking`, `traffic-analysis`, `topology`, `floor-plan`; a tab shows only when its own feature allows it
- [x] tab: MAC Tracking, needs `mac-tracking` (default)
- [x] tab: Traffic Analysis, needs `traffic-analysis`
- [x] tab: Reachability, needs `topology`
- [x] tab: Summarize, needs `topology`
- [x] tab: AP Planner, needs `floor-plan`
- [ ] link: the old paths /mac-tracking, /traffic-analysis, /topology/reachability and /topology/summarize open the matching tab

#### MAC Tracking

- [x] link: page help "MAC & ARP Table Tracking"
- [ ] gate: Collect Now, the Watch List and New Addresses edits, and per-host Collect need modify access to `inventory`
- [ ] action: Collect Now, with collection progress and result cards
- [x] tab: Search (default), Moves, Watch List, New Addresses, Free Ports, By Host
- [x] link: summary cards (Total Entries, Unique MACs, Switches Reporting, Meraki Clients, Last Collected)
- [ ] filter: Search by MAC, IP, port or Meraki client name, with Search and Clear
- [ ] dialog: MAC History, opened by History on a row
- [ ] filter: Moves status (All statuses, Open, Acknowledged) and switch ("All switches")
- [ ] action: Moves Acknowledge, Log and Acknowledge all open
- [ ] dialog: MAC Move Event Log
- [ ] action: Watch address
- [ ] dialog: Watch address and Edit (MAC address, Name, Alert when it appears, Counts as away after, Alert when it moves)
- [ ] action: watched address Edit and Delete
- [ ] action: Add rule
- [ ] dialog: Add and Edit new-address rule (Name, Look at, Inventory groups or Devices, VLANs, Learn without alerting for, Skip private addresses, Enabled, Alert severity)
- [ ] action: new-address rule Edit and Delete
- [ ] filter: Free ports "Free when not used for"; Export CSV
- [ ] dialog: Ports of a switch (Show filter by status)
- [ ] filter: By Host Silent, Reporting and All hosts
- [ ] action: By Host per-host Collect

#### Traffic Analysis

- [x] link: page help "Traffic Analysis", and a help line for each view
- [ ] filter: shared time range bar; Filter by host ("All hosts")
- [ ] link: NetFlow and sFlow running badges
- [x] tab: Top Talkers (default), Top Applications, Conversations, DSCP, AS, Timeline, Exporters, Alerts
- [ ] action: Add application on the Top Applications tab (Name, Protocol, Port or range) and Delete custom application, admin only
- [ ] action: Alerts Add rule (Name, Watch, IP address, Application or Interface index, Direction, Above, Over, Severity); Delete flow alert rule, admin only

#### Reachability and Summarize

- [ ] filter: Reachability Source, Destination, Traffic and User name; history menu
- [ ] action: Run, List networks, Reset and Clouds & Cato → Meraki
- [ ] filter: Source and Destination network filters (Sources, Providers, Kinds of network, VLANs, Name contains, Exclude, Sites, Within, Overlapping, In VPN)
- [ ] filter: verdict chips, Group by site
- [ ] action: Download Excel, Download shown rows and CSV; per-row Trace opens the path trace
- [ ] filter: Summarize Addresses, Roll up to /, At most N routes; history menu
- [ ] action: Summarize, Not Meraki and Reset; "Check overlaps against" filters

#### AP Planner

- [ ] gate: placing, editing and deleting APs need modify access to `floor-plan`
- [ ] filter: Site, Floor, Band, View (Pins, Coverage, Channels) and Environment (Open, Office, Dense)
- [ ] action: Add site, Add floor, Upload floor image and Set scale
- [ ] dialog: Add AP, Set scale, Meraki sync, Export map and Import from Meraki
- [ ] action: Import from Meraki, Sync, Meraki sync, Auto-place, Export CSV and Export map
- [ ] link: AP lists (Needs a location, Other APs), channel conflicts, the unplaced tray and coverage and channel legends
- [ ] action: AP editor (Name, Notes, per-band Channel, Width and Power, Use Meraki values, Confirm location, Use Meraki name, Keep Plexus name, Reset to Meraki location, Place on plan, Use the center, Save, Delete)

### Cloud Visibility (`/cloud-visibility/:tab?`)

- [ ] gate: needs `cloud-visibility`
- [x] link: untested-feature banner and a help line for each tab
- [x] tab: Accounts (default)
- [x] tab: Topology
- [x] tab: Flow Logs
- [x] tab: Traffic Metrics
- [x] tab: Policy
- [x] filter: Provider ("All providers") and account filter, shown on every tab but Accounts
- [x] layout: the Provider and Account filters beside the tabs take their own row on a phone and the page does not scroll sideways
- [ ] action: Add account, opens the dialog (provider first)
- [ ] dialog: Add and Edit account (fields follow the provider; stored secrets replaced on request)
- [ ] action: account Discover (confirmation), Edit and Delete (confirmation)
- [ ] link: scheduled discovery note, with Turn on when it is off
- [ ] gate: AWS and Azure near-real-time alert settings show to admins only
- [ ] filter: Topology Route focus (All routes, Flagged routes, Public egress, Hybrid path)
- [ ] filter: Flow Logs and Traffic Metrics Time window, top-list size and Timeline bucket; Rank talkers by (Source IP, Destination IP)
- [ ] action: Save sync settings, Pull all and Pull selected account
- [ ] filter: Policy Exposure, Direction and Action, with Clear

### Topology (`/topology`)

- [ ] gate: needs `topology`
- [x] link: page help "Interactive Network Map"
- [ ] filter: inventory group ("All Groups") and source (All sources, Inventory only, All integrations)
- [ ] filter: search, with the search panel
- [x] action: MAC / ARP lookup, opens the search panel (Search type Auto, MAC, IP or VLAN; results by host and port)
- [x] action: Path Mode toggle, opens the path bar
- [ ] action: Add to inventory…, with a count badge; opens the Add to Inventory dialog
- [ ] dialog: Add to Inventory (Show Meraki devices, Group Automatic by source and site or One group, filter, Device type per row, Stop after this batch, Added, Skipped and Errors)
- [x] action: View menu (Labels, VPN Tunnels, End Devices, Util Overlay, STP Overlay, Status Overlay)
- [x] action: Layout menu (Tidy tree, Physics, Circular, four Hierarchical directions, Fit to screen, Reset Positions, Layout settings)
- [x] action: Events menu with count badges (STP Events…, Changes…)
- [ ] dialog: STP Topology Events and Topology Changes, each with Acknowledge All
- [ ] action: saved views (pick one, Save view, delete a saved view)
- [x] action: Export menu (PNG, SVG, JSON, HTML download and open; with the path when one is traced)
- [ ] action: Refresh
- [x] layout: a menu opened near the right edge of the window (View, Layout, Events, Export on Topology) stays inside the window
- [x] action: Sources, opens Map Sources
- [ ] filter: STP overlay bar (scan, All VLANs, VLAN)
- [ ] link: map with zoom in, zoom out and Fit, the legends (devices, links, link status, utilization, STP port state, status ring) and a click on a device or link opening its details
- [ ] link: device details panel, resizable, Close; tabs Overview, Device, Interfaces, VLANs, MAC/ARP, Routing, VPN, Firewall, Switching, Wireless, AWS, Config, Rules, Errors, Audit (only those that apply to the device are shown)
- [ ] action: device Role selector, Open the device page, Add to Inventory
- [ ] action: Expand on the Config tab (and the MAC/ARP, Meraki and AWS detail tabs) of the details panel, with its Filter
- [ ] dialog: Running config, captured at a time, opened by Expand
- [ ] dialog: Meraki, AWS or other integration details of a device ("<device> — <tab>"), opened by Expand
- [ ] dialog: Firewall rules of an OPNsense device (Rules, Changes between backups; Interface and Search filters)
- [ ] link: link details panel, with the port details of both ends and "Mismatches detected"
- [ ] gate: Map Sources actions follow the user: Collect All, Load Sample, Collect Now and Edit need modify access to `topology`; Add Source, the collection schedule and the Meraki and Cato alert settings are admin only
- [ ] action: Map Sources Add Source choices (one per provider; cloud accounts and inventory devices link to their own pages)
- [x] dialog: Map Sources (Source, Type, Last Collection, Actions: Collect Now, Edit, Manage, Reload Sample, delete with confirmation)
- [ ] dialog: Add and Edit source form, and the setup dialog that checks credentials and runs the first collection
- [ ] dialog: Collection warnings of a source; delete collection
- [ ] action: Collect Now on the neighbors source, and Collect All when it includes it, open the Neighbor Discovery dialog
- [ ] dialog: Neighbor Discovery (scan progress, elapsed time, Stop while it runs, Close when done)
- [ ] dialog: Collect from all other devices (SSH), opened from Map Sources (group, credential, Cancel)
- [ ] dialog: Add a source, opened from the Add Source choices
- [ ] dialog: Import devices step (Inventory group, SNMP profile, Config Backups, Select all new, Select none)
- [ ] action: Path Mode bar: sites and subnets or addresses to trace, Traffic, User name (optional), As of, history, Saved paths, Clear and Save path
- [ ] gate: Save path needs modify access to `topology`, and no object-scope restriction
- [ ] dialog: Save path and Edit saved path (name, schedule, alert when it changes)
- [ ] dialog: Saved paths (All saved paths, Open on map, Run now, Edit, Delete, Accept as expected, Run as of this date)
- [ ] link: path trace result for the request and the replies, with hop details and the switch ports at each end
