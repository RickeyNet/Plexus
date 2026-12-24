# New interface (top bar) migration

The plan for moving the React frontend from the sidebar layout to the top-bar layout the user chose
("design B"). Read this before any mission or change that touches the new interface. Frontend
conventions: [overview.md](overview.md). Components to reuse: [shared-ui.md](shared-ui.md). Paths
below are under `netcontrol/static/frontend/src/` unless they start with a folder name.

## Rules for every change

- **The old interface must not change.** With the switch off, every page looks and behaves as before.
  All new styling is scoped under the selector `[data-ui="next"]` and lives in one marked section at
  the end of `netcontrol/static/css/style.css` (the repo keeps one stylesheet). Never edit a rule
  outside that section to make the new interface work.
- **Pages keep their contents.** The migration changes the frame, the shared parts and the Dashboard
  headline. It does not remove, rename or rearrange a tab, button, dialog, column or filter.
- **No colours outside the themes and no new fonts.** Use the existing theme variables (`--primary`,
  `--bg`, `--card-bg`, `--border`, `--text`, `--text-muted`, `--danger`, `--warning`, the `--space-*`
  and `--radius-*` scales) so every theme works. Inter and JetBrains Mono are already loaded. The
  only new colours are the four themes in "New themes" below.
- **One shared page list.** The sidebar and the top bar read the same items, feature gates and
  visibility rules from one module. Do not copy the list.
- **Tick the checklist.** [new-ui-checklist.md](new-ui-checklist.md) lists what each page offers and
  holds the sidebar and Dashboard rows; the rest are in [Assets](new-ui-checklist-assets.md),
  [Observe](new-ui-checklist-observe.md), [Monitoring](new-ui-checklist-monitoring.md),
  [Change](new-ui-checklist-change.md) and [Settings](new-ui-checklist-settings.md). A
  change that covers a page ticks its rows in the same change, and adds a row for anything missing.
- The tree may hold the user's uncommitted work. Do not revert, reformat or restage files you did not
  need to change. Never commit.

## The switch

- Stored per browser like the theme: a key in `lib/appearance.ts` next to `THEME_KEY`, read at start
  by `initAppearance`, applied as the `data-ui` attribute on the root element (`next` when on, absent
  when off). Default: off.
- Shown to every user in Settings > Appearance (`pages/Settings/AppearanceTab.tsx`) as
  "Try the new interface", with one line saying it can be turned off again.
- `App.tsx` renders the top bar in place of `Sidebar` when the switch is on. Nothing else in the app
  branches on the switch; shared parts differ by CSS only.

## The frame

- **Top bar**, one row, card background, a line under it: the orb and the name PLEXUS (the existing
  `.nav-orb` look, coloured by the theme), then the sections Dashboard, Assets, Observe, Change and
  Settings as tabs with a 3px underline in the primary colour on the active one, then the existing
  `HeaderSearch`, the Add source action and the user menu on the right.
- **Section row**, directly under the top bar: the pages of the active section as pill links, the
  active page on a soft primary background. Plugin pages, Help, and every feature gate and per-user
  hidden-page rule the sidebar applies must apply here too. Dashboard and Settings have no row when
  they hold a single page.
- **Page area**: centred, at most 1280px wide for form pages (Dashboards, Settings, Help,
  Credentials); full width, inside the page's side padding, for the Dashboard (`/`), tables, maps
  and canvases (`pageWidth` in `App.tsx`). Background is the theme background with a faint 48px grid drawn at about 30%
  of the border colour.
- **Phone width (375px)**: the sections collapse behind one menu button, the section row scrolls
  sideways, nothing overflows the page.

## Shared parts (CSS under the switch)

| Part | Look |
|---|---|
| Page header | Title 30px semibold, a muted one-line summary beside it, actions on the right |
| Dashboard header | One bar: title and the ? help button left; Updated, Refresh, Add source, the selector, Manage and the time range right (`PageHeader` `help`; the shell band is not drawn on `/`) |
| Dashboard panels | Span the full page area at every width (no 1280px limit). Two columns above 900px: Site beside Device Type Health, Availability beside Response Time, Busiest Interfaces beside Top Talkers, Backups beside Recent Events; a lone panel takes the row; Needs attention, alerts, Network Health, the top five lists and Devices stay full width; one column on phones (`PanelPair`, `.dashboard-pair`) |
| Tabs | Text tabs on a bottom line, 2px primary underline on the active tab, 44px tall |
| Tables | Card background, 1px border, 10px radius, header row in 12px muted semibold, 12px by 16px cells, row hover, numbers right-aligned in the mono font |
| Cards | Card background, 1px border, 10px radius, no shadow |
| Buttons | 40px tall, 6px radius; primary filled with the primary colour, others outlined |
| Fields | 40px tall, visible label above, 1px border, 6px radius |
| Status chips | Small filled label carrying a word (UP, WARN, DOWN), never colour alone |
| Dialogs | Card background, 1px border, 12px radius, same buttons and fields |

## Dashboard headline

With the switch on, the Dashboard opens with one plain sentence built from data it already loads
(for example "4 of 216 devices need attention"), one primary action that opens the list it counts,
and the existing panels below it. With nothing wrong it says so in the same place.

## New themes

The user asked for four vibrant dark themes on top of the ten existing ones. They are ordinary
themes: each is a `[data-theme="<key>"]` block placed with the other theme blocks in
`netcontrol/static/css/style.css` (not in the `[data-ui="next"]` section), a key in `VALID_THEMES`
and a label in `THEME_LABELS` in `lib/appearance.ts`. They work in both interfaces and are not in
`LIGHT_THEMES`. Adding them changes no existing theme.

| Variable | `ion` (Ion) | `plasma` (Plasma) | `pulse` (Pulse) | `lime` (Lime) |
|---|---|---|---|---|
| `--bg` | `#070c14` | `#0b0914` | `#100912` | `#0a0d08` |
| `--card-bg` | `#0d1520` | `#131022` | `#19101b` | `#12160e` |
| `--card-bg-hover` | `#121d2c` | `#191531` | `#211523` | `#171d12` |
| `--border` | `#182536` | `#221d3a` | `#2a1c2d` | `#1f2618` |
| `--border-light` | `#2a3c55` | `#352d57` | `#422c46` | `#323d27` |
| `--text` | `#e9f2fc` | `#efeaff` | `#fbeaf7` | `#eef4e6` |
| `--text-muted` | `#94a6bf` | `#a39cc0` | `#b7a0b5` | `#a0ab93` |
| `--primary` | `#4cc9ff` | `#b18cff` | `#ff6ec7` | `#b6f24a` |
| `--primary-light` | `#b5e6ff` | `#dccbff` | `#ffc2e6` | `#defaa6` |
| `--primary-dark` | `#1ea7ff` | `#8b5cf6` | `#f03ea8` | `#8fd91f` |
| `--on-primary` | `#00213a` | `#1a0b3d` | `#3a0528` | `#1a2900` |
| `--danger` | `#ff9aa8` | `#ff9aa8` | `#ff9f8a` | `#ff9aa8` |
| `--warning` | `#ffcf7a` | `#ffcf7a` | `#ffcf7a` | `#ffcf7a` |

Every other variable a theme block sets (`--secondary`, `--success`, `--info`, `--violet`,
`--bg-secondary`, `--bg-dark`, `--text-light`, `--primary-soft`, `--primary-soft-strong`,
`--primary-glow`, `--overlay`, `--topo-accent-rgb` and the `--topo-*` set) is derived the way the
`[data-theme="astral"]` block derives its own: the soft and glow values are the primary colour at
the same opacities, the backgrounds step from `--bg`, and the topology colours keep one hue per
vendor and protocol. Set `color-scheme: dark`. No background image, and no per-theme overrides
unless a contrast check needs one.

## Sweeping a page

1. Launch the app as the verify-plexus skill describes and turn the switch on. A row that needs interfaces,
   alerts, syslog or flow records: start the database with `seeded_app.py start` (verify-plexus, Launch step 1)
   before the backend's first start, and `seeded_app.py stop <id>` afterwards.
   The seeded database holds 20 switches, 3 routers, 2 firewalls, 5 access points, 5 API devices, 5 cloud
   resources, syslog and flow records, and its `extras` step: for the first two routers (`load-rtr-000001`,
   `-000002`) a route table, 3 hardware components, 2 config backups, a config drift event and a compliance
   scan result (a failing "No telnet" rule), one invented compliance profile, assignment and login, a UPS
   reading on the first and a NAS reading on the second. Other devices have none of those rows.
   The login, Invented login, belongs to the dev admin and is the default credential. For gate rows there is
   a second sign-in, `limited` / `invented-limited`: a user whose one access group (Invented no monitoring)
   holds only `dashboard`, `inventory` and `topology` (`drive.py run --user limited --password
   invented-limited`), and three more for the Monitoring gates, each in one access group: `readonly`
   (`monitoring` without modify access), `graphs` (`graph-templates` alone of the page's features) and
   `operator` (`monitoring` with modify access, no admin), password `invented-<name>`; the journeys are
   in verify-plexus `features/seeded-pages.md`. One device,
   `inv-cli-1`, has an open CPU alert and answers SSH when the backend is started with
   `seeded_app.py backend --port <api> [--id <id>]` in place of `templates/run.py` (same UTF-8 variables and log
   redirect; from the checkout `start` ran in): Run Show Commands on that alert's
   page, and a Show Commands run on that device, then end with output. Every other device fails to connect.
   It also holds one row each for IPAM (an invented source with subnets `198.51.100.0/24` and `203.0.113.0/24`
   and a DHCP server, Invented DHCP, off, with a scope and a lease on the first, all in the page's DHCP Servers
   card), Monitoring > Capacity (a DHCP pool, Invented users, on `198.51.100.0/24`: its own rows, listed on
   that tab and not on the IPAM page), Software (the first loaded router, model Invented-48 and version 15.2(1), with one open match of advisory INV-2026-0001), Sync
   (a connection and a job), Changes (a risk analysis and a deployment), Delegator (a playbook and a finished
   job, status success, so the app's job queue never runs it) and Lab (an environment with device `inv-lab-1`).
   Some of these rows are not on the page's first view. On Changes the risk analysis (of `load-rtr-000001`)
   is on the Risk Analysis tab and the deployment, Invented NTP change, on the Deployments tab
   (`/change-management/deployments`). Lab shows "Select an environment" and no device until the
   environment, Invented lab, is clicked in the list on the left; the selection is not in the URL. The Sync
   connection is on the Connections tab and the Delegator playbook on the Tasks tab. The journeys in
   `.claude/skills/verify-plexus/features/seeded-pages.md` open every one of them: run them first.
2. Open every tab of the page in the Astral and Light themes at 1280px and 375px.
   Use `drive.py run --viewport 375x812`: it applies device-size emulation, because the
   headless window alone stops at about 496px. Confirm `innerWidth` reads 375.
3. Fix overflow, unreadable contrast and broken spacing in the marked stylesheet section only.
4. Confirm each checklist row for the page still works, then tick it. Keep screenshots out of the repo.

## Order of work

Checklist and sidebar behaviour list, the switch, the shared page list, the top bar, the section
row, phone width, the shared parts one at a time, the Dashboard headline, the page sweeps by section,
user documentation and one changelog entry, then a final check that every checklist row is ticked and
the old interface is unchanged. Making the new interface the default, and removing the sidebar, are
separate later decisions for the user.
