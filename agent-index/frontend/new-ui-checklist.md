# New interface feature checklist

What each page offers, so the move to the new interface ([new-ui.md](new-ui.md)) loses nothing. One
section per page, in the order of the sidebar sections. A row is ticked only after it has been seen
working with the new interface switched on.

Row format: `- [ ] <kind>: <name>` where kind is one of tab, action, dialog, filter, link or gate.
Take pages from [../generated/frontend-routes.md](../generated/frontend-routes.md) (skip redirects)
and feature gates from [../generated/feature-keys/](../generated/feature-keys/README.md).

## Sidebar behaviour

Everything `components/Sidebar.tsx` (with `components/navVisibility.ts` and `lib/sidebarState.ts`) does
that the top bar and section row must also do.

Feature gates (rule: an entry shows unless hidden globally; ungated entries always show; an admin sees
every entry; otherwise the user needs one listed feature, or `altFeature` when set):

- [ ] gate: Dashboard needs `dashboard`
- [ ] gate: Assets > Inventory needs `inventory`
- [ ] gate: Assets > Hardware needs `inventory`
- [ ] gate: Assets > IPAM needs `ipam`
- [ ] gate: Assets > Virtualization needs `virtualization`
- [ ] gate: Assets > Organization needs `organization`
- [ ] gate: Assets > Routing needs `routing`
- [ ] gate: Assets > Circuits needs `circuits`
- [ ] gate: Assets > DCIM needs `dcim`
- [ ] gate: Assets > Sync needs `sync`
- [ ] gate: Assets > Software needs any of `software`, `upgrades`, `lifecycle`
- [ ] gate: Assets > Federation needs `federation`
- [ ] gate: Observe > Monitoring needs any of `monitoring`, `graph-templates`
- [x] gate: Observe > Compare Metrics needs `monitoring`
- [x] gate: Observe > Top Lists needs `dashboard`
- [ ] gate: Observe > Topology needs `topology`
- [ ] gate: Observe > Floor Plans needs `floor-plan`
- [ ] gate: Observe > Network Tools needs any of `mac-tracking`, `traffic-analysis`, `topology`, `floor-plan`
- [ ] gate: Observe > Cloud Visibility needs `cloud-visibility`
- [ ] gate: Observe > Reports needs `reports`
- [ ] gate: Change > Delegator (opens `/assignments`) needs any of `playbooks`, `jobs`, `templates`
- [ ] gate: Change > Configuration needs any of `config-drift`, `config-backups`; hidden-page key `configuration`
- [ ] gate: Change > Compliance needs any of `compliance`, `reports`
- [ ] gate: Change > Changes needs any of `risk-analysis`, `deployments` and the `CHANGE_LOG_FEATURES` list (`lib/objectChanges.ts`); hidden-page key `change-management`
- [ ] gate: Change > Lab / Digital Twin needs `lab`
- [ ] gate: Help and Settings have no feature, so every signed-in user sees them
- [x] gate: a section (Assets, Observe, Change, Plugins) is dropped when none of its pages is visible

Hidden pages and the page list:

- [x] gate: per-user hidden-page rule (`visKey`): an admin can hide a page for everyone in Settings > Features; the key defaults to the page's `feature`, an explicit `visKey` overrides it, and an empty key is never hidden
- [ ] gate: a page gating on several features is hidden globally only when every one of those features is hidden; hiding one leaves the page (Delegator, Software, Network Tools, Monitoring)
- [x] gate: an admin still sees every page except the globally hidden ones
- [ ] link: pages opening the old interface (`href` entries) show the tooltip "Open in classic UI" (none exist today, the code supports them)
- [x] link: the page matching the current route is marked active; the Dashboard matches `/` exactly, other pages match by path prefix
- [x] link: hovering or focusing a page link preloads its code so the click is instant

Plugin pages:

- [x] link: one Plugins section placed just before Help, listing the navigation entries of every active plugin
- [x] gate: a plugin entry needs that plugin's feature (admins see all) and is never hidden globally; the section is absent when there are no entries
- [x] link: plugin entries load only once the user is signed in

Actions:

- [x] action: Add source opens the Add source dialog over the current page; shown only when it is available to the user; tooltip "Connect Meraki, Cato, a firewall manager or a cloud account"
- [x] action: user menu, opened from the signed-in username at the bottom, showing the username

Collapse and phone:

- [ ] action: collapse or expand toggle with the labels "Collapse sidebar" and "Expand sidebar"
- [ ] gate: wide screens (over 1024px) follow the saved choice (browser key `plexus-sidebar-collapsed`, expanded when never chosen)
- [ ] gate: tablet width (1024px or less) starts collapsed; a toggle there lasts until the width leaves that band and is not saved
- [ ] gate: phone width (768px or less) is an off-canvas drawer, never collapsed
- [ ] action: the drawer closes after a destination, the Add source action or the username (user menu) link is picked; a section header only opens or closes its list
- [ ] link: when collapsed, each page shows only its icon and names itself in a tooltip, and section headers are hidden so every page stays one click away
- [ ] link: sections start closed except the one holding the current page, which is open; a click on a header overrides that until navigation moves into or out of the section
- [x] link: the PLEXUS brand (orb and name) shows at the top

## Dashboard

### Dashboard (`/`)

- [x] gate: needs `dashboard`; the entry is hidden without it, and the page itself is not blocked: a typed address opens the header with no panels, because the data is refused
- [ ] link: headline sentence under the header, e.g. "2 of 9 devices need attention", with a Show devices action that opens the problem device list
- [ ] link: headline falls back to "N critical alerts are open" with a Show alerts action that jumps to Active Alerts when no device needs attention
- [ ] link: headline all-clear wording ("All clear: nothing needs attention across N devices") with no action; hidden when no device is watched yet
- [ ] link: headline shows a skeleton placeholder while the dashboard loads
- [ ] action: Setup guide button in the header, shown only when the setup checklist is unfinished and was hidden
- [x] action: Add source in the header, shown only when available to the user; tooltip "Connect Meraki, Cato, a firewall manager or a cloud account"
- [x] filter: dashboard switcher "Switch dashboard" (Overview, each custom dashboard, "Manage dashboards…")
- [x] action: data freshness text with Refresh ("Reload every panel now")
- [x] link: page help "Your Network at a Glance"
- [x] link: critical issues banner with links that jump to the Active Alerts, devices and backups sections
- [x] action: Active Alerts Acknowledge, shown only with write access to `monitoring`
- [ ] link: Active Alerts list with a Mute action on integration problems
- [ ] dialog: Mute entity
- [x] link: setup guide card with a Dismiss action and per-step actions (enable polling, Add source, links)
- [ ] gate: Integrations section needs `topology`; it has its own Add source action and per-state count links (down, degraded, up, unknown, muted)
- [ ] link: checks panel (services, probes, path tests, SLA, tracked software), drawn only once the user has any
- [ ] gate: Network Health and the Site and Device type health rollups need `monitoring`
- [ ] link: Overall Health rings and the Group Health panel, both with count links to filtered device lists
- [ ] link: Availability panel (Uptime 24 hours, Uptime 7 days, Down now)
- [ ] link: Top five panels (CPU, memory, and interface errors when SNMP data exists)
- [ ] link: Response time panel
- [ ] gate: Bandwidth trend panel, shown only when a device has SNMP interface counters
- [ ] gate: Top talkers panel, shown only when flow data exists; Direction toggle (Source, Destination)
- [ ] filter: Devices panel health filter and Group filter ("All Groups"); View toggle (Tiles, Table)
- [ ] gate: Device panels (Network health groups, Overall Health, Devices, Availability, Top five, Response time) only once devices are polled
- [ ] gate: Backup status panel, shown only when config backups exist
- [ ] filter: Events feed filter (All and one per category)
- [ ] link: stat rings (hosts, playbooks, jobs, sources, entities), each linking only where the user has access
- [ ] link: "Not set up" card listing features not yet set up

### Dashboards list (`/dashboards`)

- [x] link: Manage, next to the dashboard switcher, opens the dashboards list
- [x] action: Import (dashboard JSON file)
- [x] action: + New Dashboard
- [ ] dialog: Create Dashboard (Name, Description, Template Variables `$group` and `$host`)
- [x] action: Delete dashboard on each card
- [ ] filter: dashboard switcher
- [x] link: each dashboard opens its viewer

### Dashboard viewer (`/dashboards/:id`)

- [ ] filter: dashboard switcher
- [x] link: Manage, next to the dashboard switcher, opens the dashboards list
- [ ] filter: variable bars "Filter by group" and "Filter by host" (All Groups, All Hosts), shown for dashboards with those variables
- [x] action: Wall (full screen wall view with a rotate selector "Rotate dashboards" and an exit button)
- [x] action: Export (dashboard JSON)
- [x] action: Share, shown only to those who can edit (its owner or an admin; a dashboard only shared with a user shows neither Share nor Edit)
- [x] dialog: Share dashboard (roles and access groups, Save sharing)
- [x] action: Edit toggle, shown only to those who can edit
- [ ] action: Add Panel and Delete Dashboard while editing
- [ ] dialog: Add and Edit panel (Panel Title, Chart Type line, bar, gauge, heatmap, table, toplist, alertlist, status, text; Text; Metric and extra metrics; Host; Host group; Severity; Alerts; Alerts, Devices or Hosts shown; Rank; Width; Height)
- [ ] action: Edit panel and Remove panel on each panel while editing
- [ ] link: empty state "No Panels Yet"

## Assets

The rows are in [new-ui-checklist-assets.md](new-ui-checklist-assets.md).

## Observe

The rows are in [new-ui-checklist-observe.md](new-ui-checklist-observe.md) and [new-ui-checklist-monitoring.md](new-ui-checklist-monitoring.md) (Monitoring and the device page).

## Change

The rows are in [new-ui-checklist-change.md](new-ui-checklist-change.md).

## Settings, Help and sign-in

The rows are in [new-ui-checklist-settings.md](new-ui-checklist-settings.md).
