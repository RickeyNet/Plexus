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
| Alerts | `/monitoring/alerts`, `/monitoring/alerts/vendor` | "Alert views": Alerts, Vendor alerts (the list: see alerts-and-alert-detail.md) |
| Events | `/monitoring/events`, `/monitoring/events/security` | "Event views": Syslog & traps, Security (IDS) |
| Availability & SLA | `/monitoring/availability`, `/monitoring/availability/integrations`, `/monitoring/availability/sla` | "Availability and SLA views": Devices, Integrations, SLA |
| Services | `/monitoring/services/<sub>` | "Service monitoring": Services, Probes, Path tests |
| Capacity | `/monitoring/capacity` | none |
| Configure | `/monitoring/configure/<sub>` | "Monitoring configuration": Alert Rules, Suppressions, Syslog Rules, SLA Targets, OID Profiles, Graph Templates, Host Templates, Graph Trees |

- Every sub-tab shows a one-line description under the sub-tab bar except
  Wireless, Certificates and Security, which open with their own.
- Devices and Integrations of Availability & SLA each have a **Period** and
  the table tabs Current state, Outages, State changes.
- Old paths redirect, keeping query and hash: `/monitoring/wireless`,
  `/monitoring/certificates`, `/monitoring/security`, `/monitoring/sla`
  (to the nested paths above); `/monitoring/rules`, `/monitoring/suppressions`,
  `/monitoring/oid-profiles`, `/monitoring/routes`, `/graph-templates`.
  `/monitoring/availability?source=|type=|state=...` or
  `/monitoring/availability#topology-availability` lands on
  `/monitoring/availability/integrations` with the query kept.
- `/monitoring/alerts/vendor` is the Vendor alerts sub-tab;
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
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name monitoring-tabs \
  --goto /monitoring --wait-text "h2.page-title >> Monitoring" --count "$T [role=tab]=7" \
  --wait-text "$T [aria-selected=true] >> Devices" --wait-text '[aria-label="Device views"] [aria-selected=true] >> Devices' --shot 01-devices \
  --click-text '[aria-label="Device views"] >> Wireless' --wait-url /monitoring/devices/wireless \
  --wait-text '[aria-label="Device views"] [aria-selected=true] >> Wireless' --shot 02-wireless \
  --click-text "$T >> Alerts" --wait-url /monitoring/alerts --wait-for '[aria-label="Search alerts"]' --shot 03-alerts \
  --click-text '[aria-label="Alert views"] >> Vendor alerts' --wait-url /monitoring/alerts/vendor \
  --wait-text "Meraki alerts" --shot 03b-vendor-alerts \
  --click-text "$T >> Events" --wait-url /monitoring/events --wait-text '[aria-label="Event views"] >> Security (IDS)' --shot 04-events \
  --click-text "$T >> Availability & SLA" --wait-url /monitoring/availability --wait-text '[aria-label="Device availability views"] >> Current state' \
  --click-text '[aria-label="Availability and SLA views"] >> Integrations' --wait-url /monitoring/availability/integrations \
  --wait-for '#topo-avail-search' --shot 05a-integrations \
  --click-text '[aria-label="Availability and SLA views"] >> SLA' --wait-url /monitoring/availability/sla \
  --wait-text '[aria-label="Availability and SLA views"] [aria-selected=true] >> SLA' --shot 05-sla \
  --click-text "$T >> Services" --wait-url /monitoring/services --wait-text '[aria-label="Service monitoring"] >> Path tests' --shot 06-services \
  --click-text "$T >> Capacity" --wait-url /monitoring/capacity --wait-text "$T [aria-selected=true] >> Capacity" --shot 07-capacity \
  --click-text "$T >> Configure" --wait-url /monitoring/configure --count '[aria-label="Monitoring configuration"] [role=tab]=8' --shot 08-configure \
  --goto /monitoring/sla --wait-url /monitoring/availability/sla --wait-text "$T [aria-selected=true] >> Availability & SLA" --shot 09-old-path-redirect \n  --goto '/monitoring/availability?state=down#topology-availability' --wait-url /monitoring/availability/integrations \n  --wait-text '[aria-label="Availability and SLA views"] [aria-selected=true] >> Integrations' --shot 10-legacy-integrations-link
```

Proof: seven tabs, each click lands on its URL with that tab selected and its
sub-tab row, the Vendor alerts and Integrations sub-tabs, eight Configure
sub-tabs, the old SLA path and an old integrations link redirected; no
"Failed to load" on any screen (`--shot` checks it).

## Gotchas

- The URL changes before a lazy sub-view renders: a screenshot right after
  `--wait-url` can still show the previous sub-tab. Wait for
  `[aria-selected=true]` of the sub-tab bar first (as above).
- Devices shows "0 HOSTS" until the first poll, even with the 16 seeded hosts.
- Tab labels repeat across rows (Devices twice, Alerts twice, Services): always
  scope `--click-text` to the tab bar's `aria-label`.
