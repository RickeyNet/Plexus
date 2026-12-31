# New interface feature checklist: Assets

The Assets pages' rows of [new-ui-checklist.md](new-ui-checklist.md), split out to keep each guide under its size limit. Same row format and ticking rule.

## Assets

### Inventory (`/inventory`)

- [x] gate: needs `inventory`
- [x] action: + New Group
- [x] action: + Add Host
- [x] action: Discover Devices
- [x] action: Import (CSV, YAML or JSON file; tooltip "Add or update hosts and groups from a CSV, YAML or JSON file")
- [x] action: Export CSV and Export YAML
- [x] action: SNMP Profiles, opens the SNMP Profiles dialog
- [x] action: Dynamic Groups, opens the Dynamic Groups dialog
- [x] filter: search "Search groups, hosts, IPs…" with Save as dynamic group
- [x] filter: Sort groups; Clear filter
- [x] action: drag to reorder groups
- [x] action: Select all hosts and per-host checkboxes, opening the bulk actions
- [x] action: group Edit, Delete and Changelog (Changelog: group name)
- [x] action: Sync on a group
- [x] action: Move host
- [x] action: host Edit and Delete
- [x] dialog: Add and Edit host (address confirmation, device model fields, serial)
- [x] dialog: New and Edit group
- [x] dialog: Discover Devices, with Discovered Devices list and SNMP Test Result
- [x] dialog: SNMP Profiles (+ New Profile, Edit, Enabled)
- [x] dialog: Dynamic Groups (New dynamic group, Match mode, delete confirmation)
- [x] dialog: bulk Edit, Move, Tag, Set SNMP profile, Set monitoring and Serial numbers
- [x] tab: host panel Config, Rules (OPNsense devices only), Interfaces, VLANs, MAC/ARP, Errors, Audit and Changelog
- [x] gate: host panel tab Config and Rules need `config-backups`; Interfaces, VLANs and Audit need `reports`; MAC/ARP needs `mac-tracking`; Errors needs `monitoring`; Changelog has no feature
- [x] link: host panel Edit, Open device page and Show on map (Topology map zoomed in on the device, needs `topology`)
- [x] gate: Edit and bulk actions follow modify access to `inventory` and the user's group scope

### Hardware (`/hardware/:tab?`)

- [x] gate: needs `inventory`
- [x] tab: Components (default)
- [x] tab: Changes
- [x] filter: Components search "Search components", Category, Status and Group
- [x] action: Components Export CSV
- [x] filter: Changes search "Search changes", Change and Category

### IPAM (`/ipam/:tab?`)

- [x] gate: needs `ipam`
- [x] gate: write actions (Define Subnet, add, edit and delete of records, sources, DHCP servers, reach rules, snapshot schedule, allocations and reservations) are admin-only
- [x] tab: Subnets (default)
- [x] tab: Aggregates
- [x] tab: VRFs
- [x] tab: VLANs
- [x] tab: VLAN groups
- [x] tab: Route targets
- [x] tab: Namespaces
- [x] tab: Reach rules
- [x] link: list and details panels (VLANs, VRFs, VLAN groups, Route targets, Aggregates) with the Widen details button; they stack, list first, at phone width
- [x] action: + Define Subnet, opens the Define a Subnet dialog (A CIDR I choose, Next free block in a range)
- [x] action: + Add Source and Sync Now, Sync, Push to IPAM and Delete on a source; Sync interval in minutes
- [x] dialog: IPAM source (name, URL, credentials, Enabled, Push host updates)
- [x] action: + Add DHCP Server
- [x] dialog: DHCP server (name, URL, credentials, Enabled)
- [x] dialog: DHCP server contents (select a server's name: scopes, and leases with search and paging)
- [x] action: Import (CSV, YAML or JSON of prefixes, IP addresses, VLANs and VRFs)
- [x] action: Export to Excel
- [x] action: Refresh
- [x] filter: Search subnets (address, CIDR, range, VRF, VLAN, source, site, tag)
- [x] filter: source, inventory group and Reach filters; Only the subnets no other source holds; Show all
- [x] filter: Sort by utilization
- [x] link: Overlaps card (shared local ranges and ranges inside cloud networks) with Show all
- [x] action: Utilization snapshots and fill alerts bar (snapshot schedule, forecast warning)
- [x] link: Next free subnet finder
- [x] link: subnet drilldown with Utilization trend (Record this subnet)
- [x] filter: drilldown address filter "Filter the addresses of this subnet" and Clear filter
- [x] action: drilldown + Add IP Allocation and + Add Reservation; Remove local allocation
- [x] action: drilldown Take next free IP, then Allocate or Give back (admin; not for a /32 or /128)
- [x] action: drilldown Edit tags and custom fields
- [x] dialog: Address history (every holder of an address, every address of a host)
- [x] action: VRFs Add VRF and Import; Edit route targets
- [x] dialog: VRF route targets
- [x] action: VLANs Add VLAN, Import and Show all sites
- [x] action: Reach rules Add reach rule
- [x] action: Aggregates, RIRs, Namespaces and VLAN groups lists with add, edit and delete (network object dialogs)
- [x] link: a subnet's VLAN link opens the VLANs tab filtered to that VLAN id (the VRF name is a badge, not a link)

### Virtualization (`/virtualization/:tab?`)

- [x] gate: needs `virtualization`; write actions need modify access
- [x] tab: Virtual machines (default)
- [x] tab: Hosts (state, load, alerts; History, Device and Map links)
- [x] tab: Clusters
- [x] tab: Datastores (state, space used, alerts; History link)
- [x] tab: Cluster types
- [x] tab: Cluster groups
- [x] action: Add virtual machine
- [x] action: Sync cloud instances (shown to admins only)
- [x] filter: Search virtual machines (name, platform or IP), Status and Cluster
- [x] dialog: Add and Edit virtual machine (name, cluster, status, role, tenant, platform, resources)
- [x] link: virtual machine details panel (cluster, site, tenant, platform, resources, primary IPs, cloud resource, description, comments)
- [x] action: details Interfaces list with Add interface
- [x] action: Add cluster
- [x] filter: Search clusters (name, type, group or site)
- [x] dialog: Add and Edit cluster
- [x] link: cluster details with Hypervisor hosts (Add host) and Virtual machines (Add virtual machine)
- [x] dialog: Add hypervisor host
- [x] action: Add cluster type and Add cluster group; edit and delete
- [x] dialog: cluster type and cluster group (name, description)

### Organization (`/organization/:tab?`)

- [x] gate: needs `organization`; Regions, Tenant groups and Tenants writes need an admin; Sites writes need an admin or the `floor-plan` feature
- [x] tab: Regions (default)
- [x] tab: Sites
- [x] tab: Tenant groups
- [x] tab: Tenants
- [x] action: Add region and Add child (a region under a region)
- [x] action: Add site
- [x] action: Add tenant group
- [x] action: Add tenant
- [x] dialog: add and edit for region, site, tenant group and tenant
- [x] link: Regions and sites tree (Show the site)
- [x] link: tenant details showing the objects the tenant owns (Owned objects)
- [x] action: edit and delete on each record

### Routing (`/routing/:tab?`)

- [x] gate: needs `routing`
- [x] gate: write actions need modify access to `routing`
- [x] tab: Autonomous systems (default)
- [x] tab: Routing instances
- [x] tab: BGP peerings
- [x] tab: Compliance
- [x] link: list and details panels (autonomous systems, instances, peerings) with the Widen details button; they stack at phone width
- [x] action: Add AS and Add instance and Add peering and Add peer group
- [x] action: Suggest from observed, opens the suggestion dialog
- [x] filter: autonomous systems search (ASN, description, RIR)
- [x] filter: instances and peerings search; Status filters; Local ASN
- [x] link: Show the AS, instance, peering and peer group details; peerings of an AS
- [x] dialog: add and edit for autonomous system, routing instance, BGP peering and peer group
- [x] link: Peer groups list with the peerings that use each group
- [x] link: Observed neighbors without a peering
- [x] link: Compliance table of intended vs observed BGP state (State, Device, Instance, Remote, Session, Detail), filtered by BGP compliance

### Circuits (`/circuits/:tab?`)

- [x] gate: needs `circuits`; write actions need modify access
- [x] tab: Circuits (default)
- [x] tab: Providers
- [x] tab: Circuit types
- [x] link: list and details panels (circuits, providers, circuit types) with the Widen details button; they stack at phone width
- [x] action: Add circuit
- [x] filter: Search circuits (circuit ID or description), Provider, Circuit type and Status; Clear filters
- [x] dialog: Add and Edit circuit (A and Z terminations, commit rate, dates, portal URL)
- [x] link: circuit details with Utilisation
- [x] action: Add provider
- [x] link: provider details with Provider networks and Add provider network
- [x] dialog: provider and provider network
- [x] action: Add circuit type
- [x] dialog: circuit type
- [x] link: Circuits on a device (device page)

### DCIM (`/dcim/:tab?`)

- [x] gate: needs `dcim`
- [x] gate: write actions need modify access to `dcim`; Create components from device type on the device page needs modify access to `inventory`
- [x] tab: Racks (default)
- [x] tab: Cables
- [x] tab: Patch panels
- [x] tab: Power
- [x] tab: Modules
- [x] filter: Racks Site filter (All sites) and search
- [x] action: Racks add, edit and delete; Rack roles; Reservations
- [x] link: rack elevation with Rack face and Rack units, Place a device (Place here), and "In the rack but not mounted"
- [x] link: rack Power feeds
- [x] action: Cables Add cable; Search cables; Termination id; Trace
- [x] dialog: Add and Edit cable
- [x] link: Rack and cables on a device (device page)
- [x] action: Patch panels Rear ports and Front ports (add, edit, delete)
- [x] action: Patch panels Console ports
- [x] action: Modules list (add, edit, delete)
- [x] action: Create components from device type (device page)
- [x] action: Power panels, Power feeds, Power ports and Power outlets (add, edit, delete)

### Sync (`/sync/:tab?`)

- [x] gate: needs `sync`; write actions need modify access
- [x] tab: Jobs (default)
- [x] tab: Run history
- [x] tab: Connections
- [x] action: Add job
- [x] dialog: Add and Edit job (connection, direction, objects, schedule, delete missing)
- [x] action: Dry run and Run now on each job
- [x] link: Run history rows open the run detail
- [x] dialog: Run detail (counts per object type, Changes filtered by Object type and Outcome, Diff, Previous and Next)
- [x] action: Add connection
- [x] dialog: Add and Edit connection (System, address, Service credential)
- [x] action: Test connection
- [x] gate: Add connection, and connection edit and delete, need an admin

### Software (`/software/:tab?`)

- [x] gate: tab Versions needs `software`; its write actions follow modify access to `software`, and some need an admin
- [x] gate: tab Upgrades needs `upgrades`; `/upgrades` redirects to `/software/upgrades`
- [x] gate: tab Lifecycle needs `lifecycle`
- [x] gate: a tab the user may not open falls back to the other ones
- [x] tab: Versions (default)
- [x] tab: Upgrades (firmware upgrade tool, from `pages/Upgrades`)
- [x] tab: Upgrades sub-tab Campaigns (default)
- [x] tab: Upgrades sub-tab Images
- [x] tab: Upgrades sub-tab Backups
- [x] filter: Search campaigns
- [x] action: New Campaign
- [x] dialog: campaign form (name, description, model pattern and image mappings, + Add Mapping)
- [x] action: campaign Edit and Delete campaign (with confirmation)
- [x] dialog: campaign viewer (select devices by status; Run prestage, Run transfer, Activate, Verify upgrade, Firmware (CPLD), Cancel running step, Cancel selected activate, Cancel reload, Confirm Logic Reset)
- [x] dialog: device Upgrade Log
- [x] dialog: phase confirmation
- [x] gate: campaign manage actions are disabled when the campaign's `can_manage` is false
- [x] action: Upload Image; dialog Upload Software Image
- [x] action: image Edit (dialog Edit Image) and Delete software image (with confirmation)
- [x] action: backup Download and Delete backup file (with confirmation)
- [x] tab: Lifecycle
- [x] action: Check connectivity
- [x] dialog: Check Feed Connectivity (stages and result)
- [x] action: Sync all sources
- [x] action: Import
- [x] dialog: Import Advisories and Field Notices (JSON)
- [x] action: Settings
- [x] dialog: Software Tracker Settings (Cisco PSIRT sync, GitHub advisories, NVD and CISA KEV enrichment)
- [x] filter: Versions search, Kind of entry (All, Security advisories, Field notices), Platform, Source and End of life (release series and hardware)
- [ ] action: Export to Excel (Versions search, Platform, Source and End of life; available with read access)
- [x] action: advisory Edit and Acknowledge; dialog Advisory
- [x] link: device version history dialog
- [x] action: + Add Series (end of life) and Edit; links to vendor end-of-life pages
- [x] tab: Lifecycle Devices
- [x] tab: Lifecycle Support contracts
- [x] tab: Lifecycle End-of-life notices
- [x] filter: Lifecycle search devices, Stage and Contract coverage
- [x] action: Add contract and Add notice; Export CSV; Run alert check
- [x] dialog: Lifecycle alert settings and contract and notice dialogs
- [x] link: device lifecycle cards on the device page (Hardware lifecycle, Support contracts, End-of-life notices)
- [x] gate: Lifecycle write actions need modify access to `lifecycle`

### Federation (`/federation`)

- [x] gate: needs `federation`
- [x] action: Add Peer
- [x] dialog: Add and Edit peer (URL, token, Enabled)
- [x] action: Test Connection on a peer
- [x] action: Sync Now on a peer
- [x] action: Edit and Delete on a peer
- [x] link: peers table (Name, Status, Sync, Token, Actions) and the Federation overview text
