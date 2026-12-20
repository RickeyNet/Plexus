# New interface feature checklist: Assets

The Assets pages' rows of [new-ui-checklist.md](new-ui-checklist.md), split out to keep each guide under its size limit. Same row format and ticking rule.

## Assets

### Inventory (`/inventory`)

- [ ] gate: needs `inventory`
- [ ] action: + New Group
- [x] action: + Add Host
- [x] action: Discover Devices
- [x] action: Import (CSV, YAML or JSON file; tooltip "Add or update hosts and groups from a CSV, YAML or JSON file")
- [x] action: Export CSV and Export YAML
- [x] action: SNMP Profiles, opens the SNMP Profiles dialog
- [x] action: Dynamic Groups, opens the Dynamic Groups dialog
- [x] filter: search "Search groups, hosts, IPs…" with Save as dynamic group
- [ ] filter: Sort groups; Clear filter
- [ ] action: drag to reorder groups
- [ ] action: Select all hosts and per-host checkboxes, opening the bulk actions
- [ ] action: group Edit, Delete and Changelog (Changelog: group name)
- [ ] action: Sync on a group
- [ ] action: Move host
- [ ] action: host Edit and Delete
- [ ] dialog: Add and Edit host (address confirmation, device model fields, serial)
- [ ] dialog: New and Edit group
- [ ] dialog: Discover Devices, with Discovered Devices list and SNMP Test Result
- [ ] dialog: SNMP Profiles (+ New Profile, Edit, Enabled)
- [ ] dialog: Dynamic Groups (New dynamic group, Match mode, delete confirmation)
- [ ] dialog: bulk Edit, Move, Tag, Set SNMP profile, Set monitoring and Serial numbers
- [ ] tab: host panel Config, Rules (OPNsense devices only), Interfaces, VLANs, MAC/ARP, Errors, Audit and Changelog
- [ ] gate: host panel tab Config and Rules need `config-backups`; Interfaces, VLANs and Audit need `reports`; MAC/ARP needs `mac-tracking`; Errors needs `monitoring`; Changelog has no feature
- [x] link: host panel Edit, Open device page and Show on map (Topology map zoomed in on the device, needs `topology`)
- [ ] gate: Edit and bulk actions follow modify access to `inventory` and the user's group scope

### Hardware (`/hardware/:tab?`)

- [ ] gate: needs `inventory`
- [x] tab: Components (default)
- [x] tab: Changes
- [x] filter: Components search "Search components", Category, Status and Group
- [x] action: Components Export CSV
- [x] filter: Changes search "Search changes", Change and Category

### IPAM (`/ipam/:tab?`)

- [ ] gate: needs `ipam`
- [ ] gate: write actions (Define Subnet, add, edit and delete of records, sources, DHCP servers, reach rules, snapshot schedule, allocations and reservations) are admin-only
- [x] tab: Subnets (default)
- [x] tab: Aggregates
- [x] tab: VRFs
- [x] tab: VLANs
- [x] tab: VLAN groups
- [x] tab: Route targets
- [x] tab: Namespaces
- [x] tab: Reach rules
- [x] link: list and details panels (VLANs, VRFs, VLAN groups, Route targets, Aggregates) with the Widen details button; they stack, list first, at phone width
- [ ] action: + Define Subnet, opens the Define a Subnet dialog (A CIDR I choose, Next free block in a range)
- [ ] action: + Add Source and Sync Now, Sync, Push to IPAM and Delete on a source; Sync interval in minutes
- [ ] dialog: IPAM source (name, URL, credentials, Enabled, Push host updates)
- [ ] action: + Add DHCP Server
- [ ] dialog: DHCP server (name, URL, credentials, Enabled)
- [ ] action: Import (CSV, YAML or JSON of prefixes, IP addresses, VLANs and VRFs)
- [x] action: Export to Excel
- [x] action: Refresh
- [ ] filter: Search subnets (address, CIDR, range, VRF, VLAN, source, site, tag)
- [ ] filter: source, inventory group and Reach filters; Only the subnets no other source holds; Show all
- [ ] filter: Sort by utilization
- [ ] link: Overlaps card (shared local ranges and ranges inside cloud networks) with Show all
- [ ] action: Utilization snapshots and fill alerts bar (snapshot schedule, forecast warning)
- [ ] link: Next free subnet finder
- [ ] link: subnet drilldown with Utilization trend (Record this subnet)
- [ ] filter: drilldown address filter "Filter the addresses of this subnet" and Clear filter
- [ ] action: drilldown + Add IP Allocation and + Add Reservation; Remove local allocation
- [ ] action: drilldown Edit tags and custom fields
- [ ] dialog: Address history (every holder of an address, every address of a host)
- [ ] action: VRFs Add VRF and Import; Edit route targets
- [ ] dialog: VRF route targets
- [ ] action: VLANs Add VLAN, Import and Show all sites
- [x] action: Reach rules Add reach rule
- [ ] action: Aggregates, RIRs, Namespaces and VLAN groups lists with add, edit and delete (network object dialogs)
- [ ] link: VLAN and VRF links open the VLANs and VRFs tabs filtered

### Virtualization (`/virtualization/:tab?`)

- [ ] gate: needs `virtualization`; write actions need modify access
- [x] tab: Virtual machines (default)
- [x] tab: Clusters
- [x] tab: Cluster types
- [x] tab: Cluster groups
- [ ] action: Add virtual machine
- [ ] action: Sync cloud instances (shown to admins only)
- [ ] filter: Search virtual machines (name, platform or IP), Status and Cluster
- [ ] dialog: Add and Edit virtual machine (name, cluster, status, role, tenant, platform, resources)
- [ ] link: virtual machine details panel (cluster, site, tenant, platform, resources, primary IPs, cloud resource, description, comments)
- [ ] action: details Interfaces list with Add interface
- [ ] action: Add cluster
- [ ] filter: Search clusters (name, type, group or site)
- [ ] dialog: Add and Edit cluster
- [ ] link: cluster details with Hypervisor hosts (Add host) and Virtual machines (Add virtual machine)
- [ ] dialog: Add hypervisor host
- [ ] action: Add cluster type and Add cluster group; edit and delete
- [ ] dialog: cluster type and cluster group (name, description)

### Organization (`/organization/:tab?`)

- [ ] gate: needs `organization`; Regions, Tenant groups and Tenants writes need an admin; Sites writes need an admin or the `floor-plan` feature
- [x] tab: Regions (default)
- [x] tab: Sites
- [x] tab: Tenant groups
- [x] tab: Tenants
- [ ] action: Add region and Add child (a region under a region)
- [ ] action: Add site
- [ ] action: Add tenant group
- [ ] action: Add tenant
- [ ] dialog: add and edit for region, site, tenant group and tenant
- [ ] link: Regions and sites tree (Show the site)
- [ ] link: tenant details showing the objects the tenant owns (Owned objects)
- [ ] action: edit and delete on each record

### Routing (`/routing/:tab?`)

- [ ] gate: needs `routing`
- [ ] gate: write actions need modify access to `routing`
- [x] tab: Autonomous systems (default)
- [x] tab: Routing instances
- [x] tab: BGP peerings
- [x] tab: Compliance
- [x] link: list and details panels (autonomous systems, instances, peerings) with the Widen details button; they stack at phone width
- [x] action: Add AS and Add instance and Add peering and Add peer group
- [ ] action: Suggest from observed, opens the suggestion dialog
- [ ] filter: autonomous systems search (ASN, description, RIR)
- [ ] filter: instances and peerings search; Status filters; Local ASN
- [ ] link: Show the AS, instance, peering and peer group details; peerings of an AS
- [ ] dialog: add and edit for autonomous system, routing instance, BGP peering and peer group
- [ ] link: Peer groups list with the peerings that use each group
- [ ] link: Observed neighbors without a peering
- [ ] link: Compliance table of intended vs observed BGP state (State, Device, Instance, Remote, Session, Detail), filtered by BGP compliance

### Circuits (`/circuits/:tab?`)

- [ ] gate: needs `circuits`; write actions need modify access
- [x] tab: Circuits (default)
- [x] tab: Providers
- [x] tab: Circuit types
- [x] link: list and details panels (circuits, providers, circuit types) with the Widen details button; they stack at phone width
- [x] action: Add circuit
- [ ] filter: Search circuits (circuit ID or description), Provider, Circuit type and Status; Clear filters
- [ ] dialog: Add and Edit circuit (A and Z terminations, commit rate, dates, portal URL)
- [ ] link: circuit details with Utilisation
- [x] action: Add provider
- [ ] link: provider details with Provider networks and Add provider network
- [ ] dialog: provider and provider network
- [x] action: Add circuit type
- [ ] dialog: circuit type
- [ ] link: Circuits on a device (device page)

### DCIM (`/dcim/:tab?`)

- [ ] gate: needs `dcim`
- [ ] gate: write actions need modify access to `dcim`; Create components from device type on the device page needs modify access to `inventory`
- [x] tab: Racks (default)
- [x] tab: Cables
- [x] tab: Patch panels
- [x] tab: Power
- [x] tab: Modules
- [x] filter: Racks Site filter (All sites) and search
- [ ] action: Racks add, edit and delete; Rack roles; Reservations
- [ ] link: rack elevation with Rack face and Rack units, Place a device (Place here), and "In the rack but not mounted"
- [ ] link: rack Power feeds
- [ ] action: Cables Add cable; Search cables; Termination id; Trace
- [ ] dialog: Add and Edit cable
- [ ] link: Rack and cables on a device (device page)
- [ ] action: Patch panels Rear ports and Front ports (add, edit, delete)
- [ ] action: Patch panels Console ports
- [ ] action: Modules list (add, edit, delete)
- [ ] action: Create components from device type (device page)
- [ ] action: Power panels, Power feeds, Power ports and Power outlets (add, edit, delete)

### Sync (`/sync/:tab?`)

- [ ] gate: needs `sync`; write actions need modify access
- [x] tab: Jobs (default)
- [x] tab: Run history
- [x] tab: Connections
- [ ] action: Add job
- [ ] dialog: Add and Edit job (connection, direction, objects, schedule, delete missing)
- [ ] action: Dry run and Run now on each job
- [ ] link: Run history rows open the run detail
- [ ] dialog: Run detail (counts per object type, Changes filtered by Object type and Outcome, Diff, Previous and Next)
- [ ] action: Add connection
- [ ] dialog: Add and Edit connection (System, address, Service credential)
- [ ] action: Test connection
- [ ] gate: Add connection, and connection edit and delete, need an admin

### Software (`/software/:tab?`)

- [ ] gate: tab Versions needs `software`; its write actions follow modify access to `software`, and some need an admin
- [ ] gate: tab Upgrades needs `upgrades`; `/upgrades` redirects to `/software/upgrades`
- [ ] gate: tab Lifecycle needs `lifecycle`
- [ ] gate: a tab the user may not open falls back to the other ones
- [x] tab: Versions (default)
- [x] tab: Upgrades (firmware upgrade tool, from `pages/Upgrades`)
- [x] tab: Upgrades sub-tab Campaigns (default)
- [x] tab: Upgrades sub-tab Images
- [x] tab: Upgrades sub-tab Backups
- [ ] filter: Search campaigns
- [ ] action: New Campaign
- [ ] dialog: campaign form (name, description, model pattern and image mappings, + Add Mapping)
- [ ] action: campaign Edit and Delete campaign (with confirmation)
- [ ] dialog: campaign viewer (select devices by status; Run prestage, Run transfer, Activate, Verify upgrade, Firmware (CPLD), Cancel running step, Cancel selected activate, Cancel reload, Confirm Logic Reset)
- [ ] dialog: device Upgrade Log
- [ ] dialog: phase confirmation
- [ ] gate: campaign manage actions are disabled when the campaign's `can_manage` is false
- [ ] action: Upload Image; dialog Upload Software Image
- [ ] action: image Edit (dialog Edit Image) and Delete software image (with confirmation)
- [ ] action: backup Download and Delete backup file (with confirmation)
- [x] tab: Lifecycle
- [ ] action: Check connectivity
- [ ] dialog: Check Feed Connectivity (stages and result)
- [ ] action: Sync all sources
- [ ] action: Import
- [ ] dialog: Import Advisories and Field Notices (JSON)
- [ ] action: Settings
- [ ] dialog: Software Tracker Settings (Cisco PSIRT sync, GitHub advisories, NVD and CISA KEV enrichment)
- [ ] filter: Versions search, Kind of entry (All, Security advisories, Field notices), Platform, Source and Series end of life
- [ ] action: advisory Edit and Acknowledge; dialog Advisory
- [ ] link: device version history dialog
- [ ] action: + Add Series (end of life) and Edit; links to vendor end-of-life pages
- [x] tab: Lifecycle Devices
- [x] tab: Lifecycle Support contracts
- [x] tab: Lifecycle End-of-life notices
- [ ] filter: Lifecycle search devices, Stage and Contract coverage
- [ ] action: Add contract and Add notice; Export CSV; Run alert check
- [ ] dialog: Lifecycle alert settings and contract and notice dialogs
- [ ] link: device lifecycle cards on the device page (Hardware lifecycle, Support contracts, End-of-life notices)
- [ ] gate: Lifecycle write actions need modify access to `lifecycle`

### Federation (`/federation`)

- [ ] gate: needs `federation`
- [ ] action: Add Peer
- [ ] dialog: Add and Edit peer (URL, token, Enabled)
- [ ] action: Test Connection on a peer
- [ ] action: Sync Now on a peer
- [ ] action: Edit and Delete on a peer
- [ ] link: peers table (Name, Status, Sync, Token, Actions) and the Federation overview text
