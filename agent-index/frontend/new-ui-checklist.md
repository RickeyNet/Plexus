# New interface feature checklist

What each page offers, so the move to the new interface ([new-ui.md](new-ui.md)) loses nothing. One
section per page, in the order of the sidebar sections. A row is ticked only after it has been seen
working with the new interface switched on.

Row format: a list item with an empty tick box, then `<kind>: <name>` where kind is one of tab, action, dialog, filter, link or gate.
Take pages from [../generated/frontend-routes.md](../generated/frontend-routes.md) (skip redirects)
and feature gates from [../generated/feature-keys/](../generated/feature-keys/README.md). No `generated/` folder? Run `python tools/build_agent_index.py` first.

## Sidebar behaviour

Everything `components/Sidebar.tsx` (with `components/navVisibility.ts` and `lib/sidebarState.ts`) does
that the top bar and section row must also do.

Feature gates (rule: an entry shows unless hidden globally; ungated entries always show; an admin sees
every entry; otherwise the user needs one listed feature, or `altFeature` when set):

- [x] gate: Dashboard needs `dashboard`
- [x] gate: Assets > Inventory needs `inventory`
- [x] gate: Assets > Hardware needs `inventory`
- [x] gate: Assets > IPAM needs `ipam`
- [x] gate: Assets > Virtualization needs `virtualization`
- [x] gate: Assets > Organization needs `organization`
- [x] gate: Assets > Routing needs `routing`
- [x] gate: Assets > Circuits needs `circuits`
- [x] gate: Assets > DCIM needs `dcim`
- [x] gate: Assets > Sync needs `sync`
- [x] gate: Assets > Software needs any of `software`, `upgrades`, `lifecycle`
- [x] gate: Assets > Federation needs `federation`
- [x] gate: Observe > Monitoring needs any of `monitoring`, `graph-templates`
- [x] gate: Observe > Compare Metrics needs `monitoring`
- [x] gate: Observe > Top Lists needs `dashboard`
- [x] gate: Observe > Topology needs `topology`
- [x] gate: Observe > Floor Plans needs `floor-plan`
- [x] gate: Observe > Network Tools needs any of `mac-tracking`, `traffic-analysis`, `topology`, `floor-plan`
- [x] gate: Observe > Cloud Visibility needs `cloud-visibility`
- [x] gate: Observe > Reports needs `reports`
- [x] gate: Change > Delegator (opens `/assignments`) needs any of `playbooks`, `jobs`, `templates`
- [x] gate: Change > Configuration needs any of `config-drift`, `config-backups`; hidden-page key `configuration`
- [x] gate: Change > Compliance needs any of `compliance`, `reports`
- [x] gate: Change > Changes needs any of `risk-analysis`, `deployments` and the `CHANGE_LOG_FEATURES` list (`lib/objectChanges.ts`); hidden-page key `change-management`
- [x] gate: Change > Lab / Digital Twin needs `lab`
- [x] gate: Help and Settings have no feature, so every signed-in user sees them
- [x] gate: a section (Assets, Observe, Change, Plugins) is dropped when none of its pages is visible

Hidden pages and the page list:

- [x] gate: per-user hidden-page rule (`visKey`): an admin can hide a page for everyone in Settings > Features; the key defaults to the page's `feature`, an explicit `visKey` overrides it, and an empty key is never hidden
- [x] gate: a page gating on several features is hidden globally only when every one of those features is hidden; hiding one leaves the page (Delegator, Software, Network Tools, Monitoring)
- [x] gate: an admin still sees every page except the globally hidden ones
- [x] link: pages opening the old interface (`href` entries) show the tooltip "Open in classic UI" (none exist today, so seen in a component test, `TopBar.legacy.test.tsx`, not in the running app)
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

- [x] action: top bar equivalent of the collapse toggle: the menu button (label "Menu") opens and closes the sections at phone width and reports `aria-expanded`; there is no collapse or saved state in the top bar
- [x] gate: wide screens (over 900px) show the sections in one row of the bar; up to 1280px Add source and the account button show only their icons, keeping their names as tooltips and screen-reader labels
- [x] gate: tablet width (900px or less): the sections take a second row of the bar that scrolls sideways when it is too narrow; nothing is saved
- [x] gate: phone width (768px or less): the sections sit behind the menu button and open as a column; the bar stays one row and nothing overflows the page at 375px
- [x] action: the open menu closes after a section is picked, on Escape (focus returns to the menu button) or on a click outside; Add source and the account button stay in the bar
- [x] link: at phone width the section row scrolls sideways, and every page link keeps its name so every page stays one tap away
- [x] link: at phone width the menu starts closed; opened, it marks the section holding the current page as active
- [x] link: the PLEXUS brand (orb and name) shows at the top

## Dashboard

### Dashboard (`/`)

- [x] gate: needs `dashboard`; the entry is hidden without it, and the page itself is not blocked: a typed address opens the header with no panels, because the data is refused
- [x] link: headline sentence under the header, e.g. "2 of 9 devices need attention", with a Show devices action that opens the problem device list
- [x] link: headline falls back to "N critical alerts are open" with a Show alerts action that jumps to Active Alerts when no device needs attention
- [x] link: headline all-clear wording ("All clear: nothing needs attention across N devices") with no action; hidden when no device is watched yet
- [x] link: headline shows a skeleton placeholder while the dashboard loads
- [x] action: Setup guide button in the header, shown only when the setup checklist is unfinished and was hidden
- [x] action: Add source in the header, shown only when available to the user; tooltip "Connect Meraki, Cato, a firewall manager or a cloud account"
- [x] filter: dashboard switcher "Switch dashboard" (Overview, each custom dashboard, "Manage dashboards…")
- [x] action: data freshness text with Refresh ("Reload every panel now")
- [x] link: page help "Your Network at a Glance"
- [x] link: critical issues banner with links that jump to the Active Alerts, devices and backups sections
- [x] action: Active Alerts Acknowledge, shown only with write access to `monitoring`
- [x] link: Active Alerts list with a Mute action on integration problems
- [x] dialog: Mute entity
- [x] link: setup guide card with a Dismiss action and per-step actions (enable polling, Add source, links)
- [x] gate: Integrations section needs `topology`; it has its own Add source action and per-state count links (down, degraded, up, unknown, muted)
- [x] link: checks panel (services, probes, path tests, SLA, tracked software), drawn only once the user has any
- [x] gate: Network Health and the Site and Device type health rollups need `monitoring`
- [x] link: Overall Health rings and the Group Health panel, both with count links to filtered device lists
- [x] link: Availability panel (Uptime 24 hours, Uptime 7 days, Down now)
- [x] link: Top five panels (CPU, memory, and interface errors when SNMP data exists)
- [x] link: Response time panel
- [x] gate: Bandwidth trend panel, shown only when a device has SNMP interface counters
- [x] gate: Top talkers panel, shown only when flow data exists; Direction toggle (Source, Destination)
- [x] filter: Devices panel health filter and Group filter ("All Groups"); View toggle (Tiles, Table)
- [x] gate: Device panels (Network health groups, Overall Health, Devices, Availability, Top five, Response time) only once devices are polled
- [x] gate: Backup status panel, shown only when config backups exist
- [x] filter: Events feed filter (All and one per category)
- [x] link: stat rings (hosts, playbooks, jobs, sources, entities), each linking only where the user has access
- [x] link: "Not set up" card listing features not yet set up

### Dashboards list (`/dashboards`)

- [x] link: Manage, next to the dashboard switcher, opens the dashboards list
- [x] action: Import (dashboard JSON file)
- [x] action: + New Dashboard
- [x] dialog: Create Dashboard (Name, Description, Template Variables `$group` and `$host`)
- [x] action: Delete dashboard on each card
- [x] filter: dashboard switcher
- [x] link: each dashboard opens its viewer

### Dashboard viewer (`/dashboards/:id`)

- [x] filter: dashboard switcher
- [x] link: Manage, next to the dashboard switcher, opens the dashboards list
- [x] filter: variable bars "Filter by group" and "Filter by host" (All Groups, All Hosts), shown for dashboards with those variables
- [x] action: Wall (full screen wall view with a rotate selector "Rotate dashboards" and an exit button)
- [x] action: Export (dashboard JSON)
- [x] action: Share, shown only to those who can edit (its owner or an admin; a dashboard only shared with a user shows neither Share nor Edit)
- [x] dialog: Share dashboard (roles and access groups, Save sharing)
- [x] action: Edit toggle, shown only to those who can edit
- [x] action: Add Panel and Delete Dashboard while editing
- [x] dialog: Add and Edit panel (Panel Title, Chart Type line, bar, gauge, heatmap, table, toplist, alertlist, status, text; Text; Metric and extra metrics; Host; Host group; Severity; Alerts; Alerts, Devices or Hosts shown; Rank; Width; Height)
- [x] action: Edit panel and Remove panel on each panel while editing
- [x] link: empty state "No Panels Yet"

## Assets

The rows are in [new-ui-checklist-assets.md](new-ui-checklist-assets.md).

## Observe

The rows are in [new-ui-checklist-observe.md](new-ui-checklist-observe.md) and [new-ui-checklist-monitoring.md](new-ui-checklist-monitoring.md) (Monitoring and the device page).

## Change

The rows are in [new-ui-checklist-change.md](new-ui-checklist-change.md).

## Settings, Help and sign-in

The rows are in [new-ui-checklist-settings.md](new-ui-checklist-settings.md).
