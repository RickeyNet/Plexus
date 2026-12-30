# New interface feature checklist: Observe

The Observe pages' rows of [new-ui-checklist.md](new-ui-checklist.md), split out to keep each guide under its size limit. Monitoring and the device page are in [new-ui-checklist-monitoring.md](new-ui-checklist-monitoring.md). Same row format and ticking rule.

## Observe

### Reports (`/reports/:tab?`)

- [x] gate: needs `reports`
- [x] link: page help "Reports", and a help line for each tab
- [x] tab: Generate (default)
- [x] tab: History
- [x] tab: Schedules
- [x] tab: Bandwidth Billing
- [x] filter: Generate Report Type (Availability, Compliance, Interface Utilization, SLA, Alerts, Capacity, Network Documentation), Group ("All Groups") and Days (hidden for Compliance and Network Documentation)
- [x] action: Generate
- [x] action: Export menu on a result (CSV; SVG, draw.io and PDF for Network Documentation)
- [x] action: History CSV and Artifacts, shown for completed runs only
- [x] dialog: Artifacts of a run (Download per file)
- [x] action: New Schedule
- [x] dialog: New and Edit Scheduled Report (Name, Report Type, Group, Days, Runs: every hour, day, week, month or Off)
- [x] action: schedule Edit, Enable or Disable and Delete, shown to an admin or the user who saved it
- [x] filter: Billing Customer ("All Customers")
- [x] action: Billing Export CSV
- [x] gate: Generate Billing and + New Circuit, and circuit Edit and Delete, need modify access to `reports`
- [x] dialog: Generate 95th Percentile Billing (Circuit, Period Start, Period End)
- [x] dialog: Create and Edit Billing Circuit (Circuit Name, Customer, Device, Interface Index and Name, Commit Rate, Burst Limit, Cost per Mbps, Currency, Billing Day, Billing Cycle, Enabled)
- [x] dialog: Billing Period Detail (opened by View on a period)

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
- [x] filter: Device and Metric (CPU, Memory, Response time, Packet loss, and each interface's In, Out and Utilization)
- [x] action: Add to chart, disabled at 12 series
- [x] action: Remove a series by its chip
- [x] filter: "Draw both units on one chart with a second axis", shown when two units can share
- [x] link: charts per unit with synced cursor, event marks and chart download; the series live in the address as `s`

### Floor Plans (`/floor-plan/:tab?`)

- [x] gate: needs `floor-plan`; the route itself is not blocked, so the page opens from a typed address and the floor plan and site data it reads (`/api/geo`) is refused without the feature; adding or changing sites, floors, plans and pins needs modify access to `floor-plan`
- [x] link: page help "Place Devices on Floor Plans"
- [x] tab: Floor plans (default)
- [x] tab: Site map
- [x] action: + Add Site, opens the Add Site dialog
- [x] action: Refresh
- [x] dialog: Add Site (Name, Address, Latitude, Longitude, Region, Status, Facility, Time zone)
- [x] link: site list with floor, pinned, host and status counts; picking a site lists its floors
- [x] action: + Add Floor and Upload Floor Plans
- [x] action: Edit Floor and Delete Floor (with confirmation)
- [x] dialog: Add Floor and Edit Floor (Floor Name, Floor Number)
- [x] dialog: Upload Floor Plans (several image files; failed files listed)
- [x] link: plan strip of a floor's plans, the main plan marked
- [x] action: plan Rename, Replace Image, Make Main and Delete Plan
- [x] dialog: Rename Plan and Replace Image
- [x] action: Edit pins toggle; drag a listed device onto the plan, drag a pin to move it
- [x] link: UNPLACED DEVICES list
- [x] link: Site map, a world map of sites coloured by health with "On the map" and "Not on the map" lists; a marker or name opens Flagged devices
- [x] dialog: Flagged devices of a site, each device linking to its page

### Network Tools (`/network-tools/:tab?/:sub?`)

- [x] gate: needs any of `mac-tracking`, `traffic-analysis`, `topology`, `floor-plan`; a tab shows only when its own feature allows it
- [x] tab: MAC Tracking, needs `mac-tracking` (default)
- [x] tab: Traffic Analysis, needs `traffic-analysis`
- [x] tab: Reachability, needs `topology`
- [x] tab: Summarize, needs `topology`
- [x] tab: AP Planner, needs `floor-plan`
- [x] link: the old paths /mac-tracking, /traffic-analysis, /topology/reachability and /topology/summarize open the matching tab

#### MAC Tracking

- [x] link: page help "MAC & ARP Table Tracking"
- [x] gate: Collect Now, the Watch List and New Addresses edits, and per-host Collect need modify access to `inventory`
- [x] action: Collect Now, with collection progress and result cards
- [x] tab: Search (default), Moves, Watch List, New Addresses, Free Ports, By Host
- [x] link: summary cards (Total Entries, Unique MACs, Switches Reporting, Meraki Clients, Last Collected)
- [x] filter: Search by MAC, IP, port or Meraki client name, with Search and Clear
- [x] dialog: MAC History, opened by History on a row
- [x] filter: Moves status (All statuses, Open, Acknowledged) and switch ("All switches")
- [x] action: Moves Acknowledge, Log and Acknowledge all open
- [x] dialog: MAC Move Event Log
- [x] action: Watch address
- [x] dialog: Watch address and Edit (MAC address, Name, Alert when it appears, Counts as away after, Alert when it moves)
- [x] action: watched address Edit and Delete
- [x] action: Add rule
- [x] dialog: Add and Edit new-address rule (Name, Look at, Inventory groups or Devices, VLANs, Learn without alerting for, Skip private addresses, Enabled, Alert severity)
- [x] action: new-address rule Edit and Delete
- [x] filter: Free ports "Free when not used for"; Export CSV
- [x] dialog: Ports of a switch (Show filter by status)
- [x] filter: By Host Silent, Reporting and All hosts
- [x] action: By Host per-host Collect

#### Traffic Analysis

- [x] link: page help "Traffic Analysis", and a help line for each view
- [x] filter: shared time range bar; Filter by host ("All hosts")
- [x] link: NetFlow and sFlow running badges
- [x] tab: Top Talkers (default), Top Applications, Conversations, DSCP, AS, Timeline, Exporters, Alerts
- [x] action: Add application on the Top Applications tab (Name, Protocol, Port or range) and Delete custom application, admin only
- [x] action: Alerts Add rule (Name, Watch, IP address, Application or Interface index, Direction, Above, Over, Severity); Delete flow alert rule, admin only

#### Reachability and Summarize

- [x] filter: Reachability Source, Destination, Traffic and User name; history menu
- [x] action: Run, List networks, Reset and Clouds & Cato → Meraki
- [x] filter: Source and Destination network filters (Sources, Providers, Kinds of network, VLANs, Name contains, Exclude, Sites, Within, Overlapping, In VPN)
- [x] filter: verdict chips, Group by site
- [x] action: Download Excel, Download shown rows and CSV; per-row Trace opens the path trace
- [x] filter: Summarize Addresses, Roll up to /, At most N routes; history menu
- [x] action: Summarize, Not Meraki and Reset; "Check overlaps against" filters

#### AP Planner

- [x] gate: placing, editing and deleting APs need modify access to `floor-plan`
- [x] filter: Site, Floor, Band, View (Pins, Coverage, Channels) and Environment (Open, Office, Dense)
- [x] action: Add site, Add floor, Upload floor image and Set scale
- [x] dialog: Add AP, Set scale, Meraki sync, Export map and Import from Meraki
- [x] action: Import from Meraki, Sync, Meraki sync, Auto-place, Export CSV and Export map
- [x] link: AP lists (Needs a location, Other APs), channel conflicts, the unplaced tray and coverage and channel legends
- [x] action: AP editor (Name, Notes, per-band Channel, Width and Power, Use Meraki values, Confirm location, Use Meraki name, Keep Plexus name, Reset to Meraki location, Place on plan, Use the center, Save, Delete)

### Cloud Visibility (`/cloud-visibility/:tab?`)

- [x] gate: needs `cloud-visibility`
- [x] link: untested-feature banner and a help line for each tab
- [x] tab: Accounts (default)
- [x] tab: Topology
- [x] tab: Flow Logs
- [x] tab: Traffic Metrics
- [x] tab: Policy
- [x] filter: Provider ("All providers") and account filter, shown on every tab but Accounts
- [x] layout: the Provider and Account filters beside the tabs take their own row on a phone and the page does not scroll sideways
- [x] action: Add account, opens the dialog (provider first)
- [x] dialog: Add and Edit account (fields follow the provider; stored secrets replaced on request)
- [x] action: account Discover (confirmation), Edit and Delete (confirmation)
- [x] link: scheduled discovery note, with Turn on when it is off
- [x] gate: AWS and Azure near-real-time alert settings show to admins only
- [x] filter: Topology Route focus (All routes, Flagged routes, Public egress, Hybrid path)
- [x] filter: Flow Logs and Traffic Metrics Time window, top-list size and Timeline bucket; Rank talkers by (Source IP, Destination IP)
- [x] action: Save sync settings, Pull all and Pull selected account
- [x] filter: Policy Exposure, Direction and Action, with Clear

### Topology (`/topology`)

- [x] gate: needs `topology`
- [x] link: page help "Interactive Network Map"
- [x] filter: inventory group ("All Groups") and source (All sources, Inventory only, All integrations)
- [x] filter: search, with the search panel
- [x] action: MAC / ARP lookup, opens the search panel (Search type Auto, MAC, IP or VLAN; results by host and port)
- [x] action: Path Mode toggle, opens the path bar
- [ ] action: Simulate failure toggle, opens the failure simulation card (picks by map click, Site and Circuit lists, Simulate failure, Close)
- [ ] layout: failure simulation result (simulation and data age notice, counts, Link to this result, Copy link, Download, Show on map); the saved paths are a table, and cards on a phone
- [x] action: Add to inventory…, with a count badge; opens the Add to Inventory dialog
- [ ] dialog: Add to Inventory (Show Meraki devices, Group Automatic by source and site or One group, filter, Device type per row, Stop after this batch, Added, Skipped and Errors) — not seen: only the Added list was shown; the Skipped and Errors lists were never seen non-empty (needs devices already in inventory plus one add that fails)
- [x] action: View menu (Labels, VPN Tunnels, End Devices, Util Overlay, STP Overlay, Status Overlay)
- [x] action: Layout menu (Tidy tree, Physics, Circular, four Hierarchical directions, Fit to screen, Reset Positions, Layout settings)
- [x] action: Events menu with count badges (STP Events…, Changes…)
- [x] dialog: STP Topology Events and Topology Changes, each with Acknowledge All
- [x] action: saved views (pick one, Save view, delete a saved view)
- [x] action: Export menu (PNG, SVG, JSON, HTML download and open; with the path when one is traced)
- [x] action: Refresh
- [x] layout: a menu opened near the right edge of the window (View, Layout, Events, Export on Topology) stays inside the window
- [x] action: Sources, opens Map Sources
- [x] filter: STP overlay bar (scan, All VLANs, VLAN)
- [x] link: map with zoom in, zoom out and Fit, the legends (devices, links, link status, utilization, STP port state, status ring) and a click on a device or link opening its details
- [x] link: device details panel, resizable, Close; tabs Overview, Device, Interfaces, VLANs, MAC/ARP, Routing, VPN, Firewall, Switching, Wireless, AWS, Config, Rules, Errors, Audit (only those that apply to the device are shown)
- [x] action: device Role selector, Open the device page, Add to Inventory
- [x] action: Expand on the Config tab (and the MAC/ARP, Meraki and AWS detail tabs) of the details panel, with its Filter
- [x] dialog: Running config, captured at a time, opened by Expand
- [x] dialog: Meraki, AWS or other integration details of a device ("<device> — <tab>"), opened by Expand
- [x] dialog: Firewall rules of an OPNsense device (Rules, Changes between backups; Interface and Search filters)
- [x] link: link details panel, with the port details of both ends and "Mismatches detected"
- [x] gate: Map Sources actions follow the user: Collect All, Load Sample and Collect Now need modify access to `topology`; Add Source, Edit, the collection schedule and the Meraki and Cato alert settings are admin only
- [x] action: Map Sources Add Source choices (one per provider; cloud accounts and inventory devices link to their own pages)
- [x] dialog: Map Sources (Source, Type, Last Collection, Actions: Collect Now, Edit, Manage, Reload Sample, delete with confirmation)
- [x] dialog: Add and Edit source form, and the setup dialog that checks credentials and runs the first collection
- [x] dialog: Collection warnings of a source; delete collection
- [x] action: Collect Now on the neighbors source, and Collect All when it includes it, open the Neighbor Discovery dialog
- [x] dialog: Neighbor Discovery (scan progress, elapsed time, Stop while it runs, Close when done)
- [x] dialog: Collect from all other devices (SSH), opened from Map Sources (group, credential, Cancel)
- [x] dialog: Add a source, opened from the Add Source choices
- [x] dialog: Import devices step (Inventory group, SNMP profile, Config Backups, Select all new, Select none)
- [x] action: Path Mode bar: sites and subnets or addresses to trace, Traffic, User name (optional), As of, history, Saved paths, Clear and Save path
- [x] gate: Save path needs modify access to `topology`, and no object-scope restriction
- [x] dialog: Save path and Edit saved path (name, schedule, alert when it changes)
- [x] dialog: Saved paths (All saved paths, Open on map, Run now, Edit, Delete, Accept as expected, Run as of this date)
- [x] link: path trace result for the request and the replies, with hop details and the switch ports at each end
