# Monitoring tabs and sub-tabs

**Observe > Monitoring** groups everything Plexus watches into seven tabs, some
with a row of sub-tabs. Each tab and sub-tab has its own URL. Source:
`src/pages/Monitoring/Monitoring.tsx` (`TABS`), `monitoringTabs.ts` (sub-tabs
and moved paths), `configureTabs.ts`, `serviceMonitoring.ts`,
`MonitoringSubTabs.tsx` (under `netcontrol/static/frontend/`).

## Sub-features

Top row, tab bar `[aria-label="Monitoring sections"]`:

| Tab | URL | Sub-tab bar (`aria-label`) and sub-tabs |
|-----|-----|------------------------------------------|
| Devices (default) | `/monitoring`, `/monitoring/devices/<view>` | "Device views": Devices, Wireless, Certificates |
| Alerts | `/monitoring/alerts` | none: one list, the Source filter picks the kind (see alerts-and-alert-detail.md) |
| Events | `/monitoring/events`, `/monitoring/events/security` | "Event views": Syslog & traps, Security (IDS) |
| Availability & SLA | `/monitoring/availability`, `/monitoring/availability/integrations`, `/monitoring/availability/sla` | "Availability and SLA views": Devices, Integrations, SLA |
| Services | `/monitoring/services/<sub>` | "Service monitoring": Services, Probes, Path tests |
| Capacity | `/monitoring/capacity` | none |
| Configure | `/monitoring/configure`, `/monitoring/configure/<sub>` | "Monitoring configuration": Rules, Suppressions, Not monitored, SLA Targets, OID Profiles, Graphs |

- Every sub-tab shows a one-line description under the sub-tab bar except
  Wireless, Certificates and Security, which open with their own. Alerts
  has no sub-tab bar; its line sits above Right now.
- Configure > Rules is one page by a **Kind** select (`?kind=metric`,
  `baseline`, `state`, `design`, `syslog`, `trap`, `feed`; none: every kind, an `h3` per
  section: Metric rules, Baseline rules, Running state checks, Design checks, Syslog rules, Trap rules, Vendor
  alert feeds). Each rule shows its open alerts, "N open" linking
  `/monitoring/alerts?rule=<id>` (alert rules) or
  `?metric=baseline_<metric>` / `running_check_<id>` / `syslog_<key>` / `trap_<key>`, "0" unlinked when none; a rule,
  suppression or SLA target on one device links it. Graphs has three
  sections (`#graph-templates`, `#host-templates`, `#graph-trees`), no
  third tab row. A user with only `monitoring` sees four sub-tabs, only
  `graph-templates` just Graphs (`ConfigureTab.test.tsx`).
- Availability & SLA has no third tab row: Devices and Integrations each
  have a **Period** (`?days=`), the state table and "Outages in the last N
  days" under it; a device row opens `?host=<id>` (its outages and state
  changes), an integration row `?entity=<provider>:<org>:<type>:<id>` (the
  entity view); an SLA row opens its detail by `?host=<id>`. An old
  `?view=` link lands on the one page.
- Old paths redirect, keeping query and hash: `/monitoring/wireless`,
  `/monitoring/certificates`, `/monitoring/security`, `/monitoring/sla`
  (to the nested paths above), `/monitoring/alerts/vendor` (to `/monitoring/alerts`); `/monitoring/rules`, `/monitoring/suppressions`,
  `/monitoring/oid-profiles`, `/monitoring/routes`, `/graph-templates`;
  `/monitoring/configure/syslog-rules` and `/alert-feeds` (to `?kind=syslog`,
  `?kind=feed`), `/monitoring/configure/graph-templates`, `/host-templates`,
  `/graph-trees` (to `/monitoring/configure/graphs#<section>`).
  `/monitoring/availability?source=|type=|state=...` or
  `/monitoring/availability#topology-availability` lands on
  `/monitoring/availability/integrations` with the query kept.
- `/monitoring/alerts/vendor` redirects to the one list;
  `/monitoring/alerts/<number>` is still one alert's page.

## How to get to it (user POV)

Sidebar **Observe > Monitoring**, or open `/monitoring`. Click a tab, then a
sub-tab; the URL follows. A user without the `monitoring` feature does not
see the tabs it gates (Configure shows while any of its sub-tabs would).

## Driving it with drive.py

No seed data. One pass over every tab, with the end state checked before
each screenshot:

```
T='[aria-label="Monitoring sections"]'
H3="[...document.querySelectorAll('h3')].map(h => h.textContent).join('|')"
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name monitoring-tabs \
  --goto /monitoring --wait-text "h2.page-title >> Monitoring" --count "$T [role=tab]=7" \
  --wait-text "$T [aria-selected=true] >> Devices" --wait-text '[aria-label="Device views"] [aria-selected=true] >> Devices' --shot 01-devices \
  --click-text '[aria-label="Device views"] >> Wireless' --wait-url /monitoring/devices/wireless \
  --wait-text '[aria-label="Device views"] [aria-selected=true] >> Wireless' --shot 02-wireless \
  --click-text "$T >> Alerts" --wait-url /monitoring/alerts --wait-for '[aria-label="Search alerts"]' --shot 03-alerts \
  --goto /monitoring/alerts/vendor --wait-url /monitoring/alerts --wait-for '[aria-label="Filter by source"]' --shot 03b-vendor-redirect \
  --click-text "$T >> Events" --wait-url /monitoring/events --wait-text '[aria-label="Event views"] >> Security (IDS)' --shot 04-events \
  --click-text "$T >> Availability & SLA" --wait-url /monitoring/availability --wait-text 'h3 >> Outages in the last 7 days' \
  --assert "!document.querySelector('[aria-label=\"Device availability views\"]')" --shot 05-availability-devices \
  --goto '/monitoring/availability?view=outages&days=30' --wait-text 'h3 >> Outages in the last 30 days' \
  --click-text '[aria-label="Availability and SLA views"] >> Integrations' --wait-url /monitoring/availability/integrations \
  --wait-for '#topo-avail-search' --assert "!document.querySelector('[aria-label=\"Integration availability views\"]')" --shot 05a-integrations \
  --click-text '[aria-label="Availability and SLA views"] >> SLA' --wait-url /monitoring/availability/sla \
  --wait-text '[aria-label="Availability and SLA views"] [aria-selected=true] >> SLA' --assert "!document.querySelector('[aria-label=\"SLA views\"]')" --shot 05-sla \
  --click-text "$T >> Services" --wait-url /monitoring/services --wait-text '[aria-label="Service monitoring"] >> Path tests' --shot 06-services \
  --click-text "$T >> Capacity" --wait-url /monitoring/capacity --wait-text "$T [aria-selected=true] >> Capacity" --shot 07-capacity \
  --click-text "$T >> Configure" --wait-url /monitoring/configure --count '[aria-label="Monitoring configuration"] [role=tab]=5' \
  --wait-for '[aria-label="Cato checks"]' --assert "($H3).includes('Trap rules') && ($H3).includes('Vendor alert feeds')" --shot 08-configure \
  --goto /monitoring/configure/syslog-rules --wait-url '/monitoring/configure?kind=syslog' \
  --wait-text 'h3 >> Syslog rules' --assert "!($H3).includes('Trap rules') && !($H3).includes('Metric rules')" --shot 08a-configure-kind-syslog \
  --goto /monitoring/configure/graph-trees --wait-url /monitoring/configure/graphs \
  --wait-text '[aria-label="Monitoring configuration"] [aria-selected=true] >> Graphs' --wait-for '#graph-trees' --shot 08b-configure-graphs \
  --goto /monitoring/sla --wait-url /monitoring/availability/sla --wait-text "$T [aria-selected=true] >> Availability & SLA" --shot 09-old-path-redirect \
  --goto '/monitoring/availability?state=down#topology-availability' --wait-url /monitoring/availability/integrations \
  --wait-text '[aria-label="Availability and SLA views"] [aria-selected=true] >> Integrations' --shot 10-legacy-integrations-link
```

Proof: seven tabs, each click lands on its URL with that tab selected and its
sub-tab row (none on Alerts), no third row on Availability & SLA (an old
`?view=` link on the one page, its period kept), the old Vendor alerts path redirected to the
one list, the Integrations sub-tab, five Configure sub-tabs (Rules with every Kind, an old
Syslog Rules path on Kind Syslog rules only, an old Graph Trees path on
Graphs), the old SLA path and an old integrations link redirected; no
"Failed to load" on any screen (`--shot` checks it).

### Configure > Rules: open alert count

Seed one alert rule on the first host with one open alert (`psql` on the
verify database: an `alert_rules` row with `host_id`, a `monitoring_alerts`
row with its `rule_id`), then:

```
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name monitoring-rule-count \
  --goto '/monitoring/configure?kind=metric' --wait-text '1 open' --wait-text 'Device: <host>' --shot 01-rule-count \
  --click 'a[href="/monitoring/alerts?rule=<id>"]' --wait-url '/monitoring/alerts?rule=<id>' --wait-text 'Rule: <rule name>' --shot 02-alerts-by-rule \
  --click-text 'Rule: <rule name>' --assert "!location.search.includes('rule=')" --shot 03-rule-chip-cleared \
  --goto /monitoring/configure/alert-feeds --wait-url '/monitoring/configure?kind=feed' --wait-for '[aria-label="Cato checks"]' --shot 04-feeds
```

## Gotchas

- `--wait-text 'h3 >> X'` reads only the first `h3`; Rules has one per Kind,
  so check the others with `--assert` over `$H3` (above). `--click-text 'a >>
  ...'` likewise scopes to the first link: click the count by its `href`.

- The URL changes before a lazy sub-view renders: a screenshot right after
  `--wait-url` can still show the previous sub-tab. Wait for
  `[aria-selected=true]` of the sub-tab bar first (as above).
- Devices shows "0 HOSTS" until the first poll, even with the 16 seeded hosts.
- Tab labels repeat across rows (Devices twice, Alerts twice, Services): always
  scope `--click-text` to the tab bar's `aria-label`.
