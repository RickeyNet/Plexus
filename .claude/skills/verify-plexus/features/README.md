# Feature map (verify-plexus)

One file per user-facing feature: what a user does, how to reach it, the
`drive.py` journey that proves it, and what trips it up. Run the journeys
against an instance you launched with `../SKILL.md`; each one signs in by itself.

| Feature | File | Routes | Seed data | Last proved |
|---------|------|--------|-----------|-------------|
| Sign-in and Dashboard (smoke) | [sign-in-and-dashboard.md](sign-in-and-dashboard.md) | `/` | none (fresh database) | 2026-12-09 |
| Monitoring tabs and sub-tabs | [monitoring-tabs.md](monitoring-tabs.md) | `/monitoring/:tab?/:sub?` | none | 2026-12-14 |
| Monitoring drill-down: every surface to its detail and why, old URLs, keyboard, read-only and one-group users | [monitoring-drilldown.md](monitoring-drilldown.md) | `/monitoring/...`, `/`, `/devices/:hostId/:tab?`, `/inventory`, `/topology` | [monitoring-drilldown-seed.py](monitoring-drilldown-seed.py), [monitoring-drilldown.sql](monitoring-drilldown.sql), [device-page.sql](device-page.sql), Inventory group seeded in its journey | 2026-12-16 (Inventory and Meraki); others 2026-12-14 |
| Alerts, alert detail, acknowledge | [alerts-and-alert-detail.md](alerts-and-alert-detail.md) | `/monitoring/alerts`, `/monitoring/alerts/:alertId` | two polls of the seeded demo hosts (Poll Now) | 2026-12-14, except "Acknowledge all matching" |
| Mute integration entities, one or many | [integration-mutes.md](integration-mutes.md) | `/monitoring/availability` | `POST /api/sources/sample` (demo Meraki org) | 2026-12-10 |
| Device page (health header, UPS and NAS cards, subnet card, tabs) | [device-page.md](device-page.md) | `/devices/:hostId/:tab?` | [device-page.sql](device-page.sql) (UPS and NAS state of two demo hosts, a maintenance window) | 2026-12-14 |
| Wireless access points and client search | [wireless.md](wireless.md) | `/monitoring/devices/wireless`, `/monitoring/devices/clients` | `POST /api/sources/sample` (demo Meraki org) | 2026-12-16 |
| AP planner on floor plans | [ap-planner.md](ap-planner.md) | `/network-tools/ap-planner` | `POST /api/sources/sample` (demo Meraki org) | 2026-12-10 |
| Floor plans: several plans per floor, pins per plan | [floor-plans.md](floor-plans.md) | `/floor-plan` | none (fresh database) | 2026-12-11 |
| IPAM: reach of a subnet (routed or local), Reach filter | [ipam-reach.md](ipam-reach.md) | `/ipam` | `POST /api/sources/sample` (demo Meraki org) | 2026-12-11 |
| IPAM: overlaps badge to its findings, Export to Excel download, subnet fill alert | [ipam-overlaps-export-fill.md](ipam-overlaps-export-fill.md) | `/ipam`, `/monitoring/alerts` | `POST /api/sources/sample` (demo Meraki org), [ipam-overlaps-export-fill.sql](ipam-overlaps-export-fill.sql), download check [ipam-export-download.py](ipam-export-download.py) | 2026-12-22 |
| Show commands: refused command, run on a group, output, two runs compared | [show-commands.md](show-commands.md) | `/show-commands` | a pretend SSH device (in the file) | 2026-12-14 |
| State captures: on demand, around a deployment, two compared | [state-captures.md](state-captures.md) | `/change-management/state`, `/change-management/deployments` | a pretend SSH device (in the file) | 2026-12-15 |
| Path trace by URL, a path test run on the map | [path-trace-links.md](path-trace-links.md) | `/topology?trace_src=&trace_dst=`, `?path_test=&path_run=` | `POST /api/sources/sample` (demo Meraki org), [path-trace-links.sql](path-trace-links.sql) | 2026-12-15 |
| Path trace as a remote user picked by name, in Path Mode and in a sweep | [path-trace-user.md](path-trace-user.md) | `/topology`, `/network-tools/reachability` | `POST /api/sources/sample?provider=cato` (in the journey) | 2026-12-23 |
| Saved paths: save a trace, as of a past date, two runs compared, the change alert | [saved-paths.md](saved-paths.md) | `/topology?saved_path=` | [saved-paths.sql](saved-paths.sql) (configuration backups of two demo hosts) | 2026-12-15 |
| MAC tracking: schedule, watch list, new addresses, free ports | [endpoint-tracking.md](endpoint-tracking.md) | `/network-tools/mac?mac=&view=`, `/settings/discovery` | [endpoint-tracking.sql](endpoint-tracking.sql), [endpoint-tracking-next-read.sql](endpoint-tracking-next-read.sql) | 2026-12-15 |
| Compliance scan, findings, fix preview | [compliance.md](compliance.md) | `/compliance/:tab?` | [compliance.sql](compliance.sql) (config backups of two demo hosts) | 2026-12-10 |
| Chart drag zoom and Reset zoom on the shared line chart | [chart-zoom.md](chart-zoom.md) | `/devices/:hostId` (Overview charts) | [device-page.sql](device-page.sql) (battery samples of one demo host) | 2026-12-19 |
| System health: Plexus's own sweeps, background jobs, receivers, queues | [system-health.md](system-health.md) | `/settings/system` | one poll (any seed) | 2026-12-14 |
| Alerting and collection screens: incidents, event volume and saved searches, baseline rules, rule Test, interface estimates, custom pollers, polling choices, routing and escalation, discovery crawl, telemetry receiver | [alerting-collection.md](alerting-collection.md) | `/monitoring/...`, `/monitoring/incidents/:id`, `/devices/:hostId/interfaces`, `/settings/{notifications,discovery,event-receivers,monitoring}` | [alerting-collection.sql](alerting-collection.sql) (before the drill-down seed), the drill-down seed, [alerting-collection-seed.py](alerting-collection-seed.py) | 2026-12-14 |
| Software > Versions: filter by Source and download the Excel workbook | [software-export-download.md](software-export-download.md) | `/software` | `seeded_app.py start`, [download journey](software-export-download.py) | Not run |
| Upgrade campaign: confirm the second switch of a vPC pair, and wait while another process works on the pair | [upgrade-second-peer.md](upgrade-second-peer.md) | `/software/upgrades` | [upgrade-second-peer.sql](upgrade-second-peer.sql) | 2026-12-23 |
| Seeded pages: the invented rows of a sweep database on IPAM, Software, Sync, Changes, Delegator, Lab and Monitoring > Capacity, the device page as the seeded user without `monitoring`, and the Monitoring page gates as the four seeded gate users | [seeded-pages.md](seeded-pages.md) | `/monitoring`, `/ipam`, `/software`, `/sync/:tab?`, `/change-management/:tab?`, `/jobs`, `/tasks`, `/lab`, `/monitoring/capacity?pool=`, `/devices/1` | `seeded_app.py start` (its `extras` step) | 2026-12-22 |

## Conventions in the journeys

- `<ui>` is your Vite port. The commands run from the repo root in Git Bash;
  `MSYS_NO_PATHCONV=1` keeps `/paths` from being rewritten to Windows paths.
- Stable handles, in this order: a tab bar's `aria-label` with
  `[role=tab][aria-selected=true]`, the page title `h2.page-title`, a dialog
  `[role=dialog]`, a form field's `<label>` (`--fill-label`), an `aria-label`,
  then visible button text (`--click-text`). No coordinates, no tab order.
- Tab state lives in the URL (`usePathTab`): check `--wait-url` and the
  selected tab, then shoot. Wait for the end state before `--shot`; a lazy
  view keeps the old screen up for a moment after the URL changes.
- `--shot` fails on "Failed to load" (a `QueryError`) or "Something went
  wrong" (the error boundary).
- A feature added to the app gets a file here and a row above; a journey that
  no longer matches the app is fixed here, a broken app is reported, not
  papered over.

## Phone width

Add `--viewport 375x812` to `drive.py run`. Prove it once per sweep with
`--eval "window.innerWidth"`, which must give 375: a bare headless window
stops near 490px, so a narrow window alone is not a phone.

## Evidence folder

Each run writes a folder under the system temp `plexus-verify` folder: a PNG
and a TXT per shot, and `result.json` with the console and HTTP errors.
`--out` or `PLEXUS_VERIFY_EVIDENCE` moves it; never into the repo.

## When Vite refuses to start

"Found another Vite dev process for this project" is another session's server
on the same cache folder. Leave it running and do not bypass the check: give
yours its own cache. Save this in your scratch folder, add `--config <file>`
to the Vite command, and delete the cache folder at cleanup:

```js
const frontend = 'file:///<repo>/netcontrol/static/frontend/';
const vite = await import(frontend + 'node_modules/vite/dist/node/index.js');
export default async (env) => {
  const base = await vite.loadConfigFromFile(env, '<repo>/netcontrol/static/frontend/vite.config.ts');
  return vite.mergeConfig(base.config, { cacheDir: 'node_modules/.vite-verify-<ui>' });
};
```
