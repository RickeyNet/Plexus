# Device page

`/devices/<host id>`: one inventory host's health header, its newest poll,
its vendor status card (an APC UPS, a Synology NAS), the IPAM subnet that
holds it, and seven tabs. Source, under `netcontrol/static/frontend/src/`:
`pages/DeviceDetail/DeviceDetail.tsx` (tabs, help text, subnet card, Overview
charts, the old tab redirect), `TimelineTab.tsx` (merge: `timeline.ts`),
`InterfaceDetail.tsx` with `ErrorTrendingTab.tsx` and `QosTab.tsx` (the
interface errors and QoS parts), `lib/devicePath.ts` (tabs, `MOVED_DEVICE_TABS`), `DeviceHealthHeader.tsx` (its lines: `lib/healthReason.ts`),
`DeviceInfoBar.tsx`, `UpsStatusCard.tsx`, `SynologyStatusCard.tsx`,
`api/deviceDetail.ts`. Routes: `/api/monitoring/polls/{host_id}/history`
(`device_type` picks the status card and the charts, `vrf_name` the subnet),
`/api/monitoring/hosts/{host_id}/vendor-status`,
`/api/monitoring/hosts/{host_id}/health`, `/api/ipam/address/{ip}`; the
Timeline reads `/api/monitoring/alerts`, `/api/metrics/events`,
`/api/changes` and `/api/availability/transitions` (`host_id`).

## Sub-features

- Health header `[aria-label="Device health"]`, above the tabs on every tab:
  "Health", the state badge (OK, Warning, Critical, Down, Unreachable), "N
  open alerts" (links to the Alerts tab filtered to the host), one line per
  open reason (severity, a link naming the alert, interface, certificate, SLA
  target, probe or service, then message · measure · since · raised by), the
  suppression and maintenance windows in force, "Nothing open" when clean.
- Info bar: Hostname, IP, **Type** (the device type), Liveness, CPU, Memory,
  Interfaces, Uptime, Last Poll.
- Status card of a UPS (UPS output, Battery, Runtime left, UPS model) or a NAS.
- Subnet card: the most specific subnet in the host's VRF, a "VRF: <name>"
  badge, "Utilization: 0% (used/total)"; the subnet links to `/ipam?q=<subnet>`.
- Tab bar `[aria-label="Device sections"]`: Overview, Interfaces, Routes,
  Flow, Timeline, Compliance, Hardware; the tab is in the URL
  (`/devices/<id>/<tab>`). An old tab in a URL lands on its new home:
  `errors` and `qos` on Interfaces `#errors-qos`, `alerts`, `syslog` and
  `changelog` on Timeline `?kind=alert|syslog|change`, `certificates` on
  Hardware `#certificates`.
- Interfaces: each interface name links to its row detail (`?if=<name>`:
  traffic, errors and discards with chart and events, QoS classes); below the
  tables **Errors and QoS by interface** (open error events, interfaces with
  errors or a QoS policy).
- Timeline: a **Kind** filter (All, Alerts, Syslog, Changes, Up / down) in
  `?kind=`; an alert's text opens its alert page, **Correlate** its
  correlation; Changes is the paged change log field by field.
- Hardware: the components and their history, then **Certificates** with
  **Check now**.
- Each tab opens with its own help banner, by title. Overview: "Device Health
  at a Glance" over CPU, memory, response time and packet loss; for a UPS,
  "UPS Health at a Glance" over battery, load, runtime, voltage, frequency,
  temperature, response time and packet loss.

## How to get to it (user POV)

**Assets > Inventory**, click a host's row, **Open device page**; or
**Detail** on **Monitoring > Devices**.

## Driving it with drive.py

Seed: the demo hosts of a fresh database, and [device-page.sql](device-page.sql)
for the vendor state, as no UPS or NAS answers SNMP here, and a maintenance
window over every host for the header. `<psql>` is the one
of your Postgres.

The journey edits three hosts as a user (ACC-A1 into VRF blue, WAN-RTR1 to a
UPS, WAN-RTR2 to a NAS), polls, opens their pages and ACC-A2's (the same range
outside the VRF), then every tab, then polls again so ACC-A2 is down and
follows its reason's link to the alert:

```
Q='[aria-label="Search inventory"]'; ONE='input[aria-label^="Select all hosts in"]=1'
T='[aria-label="Device sections"]'; H='[aria-label="Device health"]'; GONE="!document.querySelector('[role=dialog]')"
K='[aria-label="Kind"]'; OLD() { echo "location.assign(location.pathname.replace(/^(\/devices\/[0-9]+).*/, '\$1/$1'))"; }
row() { echo "tr:has(input[aria-label=\"Select $1\"])"; }
<psql> -h 127.0.0.1 -p <pg> -U plexus -d <db> -v ON_ERROR_STOP=1 -f .claude/skills/verify-plexus/features/device-page.sql &&
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name device-page --viewport 1500x1400 --timeout 120 \
  --goto /inventory --fill "$Q=ACC-A1" --count "$ONE" --click "$(row ACC-A1) .btn-secondary" --wait-text "[role=dialog] >> Edit Host" \
  --fill-label "[role=dialog] >> VRF=blue" --click-text "[role=dialog] >> Save" --assert "$GONE" \
  --fill "$Q=WAN-RTR1" --count "$ONE" --click "$(row WAN-RTR1) .btn-secondary" --wait-text "[role=dialog] >> Edit Host" \
  --fill-label "[role=dialog] >> Platform=APC Smart-UPS" --click-text "[role=dialog] >> Save" --assert "$GONE" \
  --fill "$Q=WAN-RTR2" --count "$ONE" --click "$(row WAN-RTR2) .btn-secondary" --wait-text "[role=dialog] >> Edit Host" \
  --fill-label "[role=dialog] >> Platform=Synology NAS" --click-text "[role=dialog] >> Save" --assert "$GONE" --shot 01-edited \
  --goto /monitoring --click-text "Poll Now" --wait-for '[aria-label="Dismiss poll progress"]' --click '[aria-label="Dismiss poll progress"]' \
  --goto /inventory --fill "$Q=ACC-A2" --count "$ONE" --click "$(row ACC-A2)" --click-text "Open device page" \
  --wait-text "10.0.10.0/24" --wait-text "(4/254)" --absent-text "VRF:" \
  --wait-text "$H >> Health" --wait-text "$H >> Maintenance window: Journey maintenance" --shot 02-no-vrf \
  --goto /inventory --fill "$Q=WAN-RTR1" --count "$ONE" --click "$(row WAN-RTR1)" --click-text "Open device page" \
  --wait-text "UPS Health at a Glance" --wait-text "apc_ups" --wait-text "Smart-UPS 1500" --wait-text "Battery Capacity %" \
  --wait-for canvas --absent-text "CPU %" --shot 03-ups \
  --goto /inventory --fill "$Q=WAN-RTR2" --count "$ONE" --click "$(row WAN-RTR2)" --click-text "Open device page" \
  --wait-text "synology_dsm" --wait-text "DS1621+" --wait-text "Device Health at a Glance" --wait-text "CPU %" --shot 04-nas \
  --goto /inventory --fill "$Q=ACC-A1" --count "$ONE" --click "$(row ACC-A1)" --click-text "Open device page" \
  --wait-text "VRF: blue" --wait-text "(1/254)" --shot 05-vrf \
  --click-text "$T >> Interfaces" --wait-text "Per-Interface Metrics" --wait-text "Errors and QoS by interface" --wait-text "No circuit terminates" --shot 06-interfaces \
  --click-text "$T >> Routes" --wait-text "Watched prefixes" --wait-text "No net change in this window" --shot 07-routes \
  --click-text "$T >> Flow" --wait-text "has not been seen as a flow exporter" --shot 08-flow \
  --click-text "$T >> Timeline" --wait-text "What Happened on This Device" --wait-text "table[aria-label=Timeline] >> Update" --wait-text "table[aria-label=Timeline] >> Up / down" --wait-for "$H" --shot 09-timeline \
  --click-text "$K >> Changes" --wait-url "kind=change" --wait-text "vrf_name" --shot 10-timeline-changes \
  --click-text "$K >> Alerts" --wait-url "kind=alert" --wait-text "No alert entries for this device" --shot 11-timeline-alerts \
  --click-text "$T >> Compliance" --wait-text "No compliance data for this device" --shot 12-compliance \
  --click-text "$T >> Hardware" --wait-text "No hardware changes recorded" --wait-text "Certificates" --wait-text "Check now" --shot 13-hardware \
  --eval "$(OLD syslog)" --wait-url "/timeline?kind=syslog" --wait-text "What Happened on This Device" --shot 14-old-syslog \
  --eval "$(OLD qos)" --wait-url "/interfaces" --wait-text "Errors and QoS by interface" --shot 15-old-qos \
  --eval "$(OLD certificates)" --wait-url "/hardware" --wait-text "Hardware Components and Certificates" --shot 16-old-certificates \
  --click-text "10.0.10.0/24" --wait-url "/ipam?q=" --wait-for '[aria-label="Search subnets"]' --assert "document.querySelector('[aria-label=\"Search subnets\"]').value==='10.0.10.0/24'" --shot 17-ipam \
  --goto /monitoring --click-text "Poll Now" --wait-for '[aria-label="Dismiss poll progress"]' --click '[aria-label="Dismiss poll progress"]' \
  --goto /inventory --fill "$Q=ACC-A2" --count "$ONE" --click "$(row ACC-A2)" --click-text "Open device page" \
  --wait-text "$H >> Down" --wait-text "$H >> Host is down" --wait-text "$H >> raised by the poller" --absent-text "$H >> Nothing open" --shot 18-health-down \
  --click-text "$H >> Alert #" --wait-url "/monitoring/alerts/" --wait-text "Host is down" --shot 19-reason-alert
```

Proof: the health header over every tab's shot; on a fresh database
`02-no-vrf` shows "OK", "Nothing open" and the maintenance line (one poll is
not yet down), `18-health-down` the "Down" badge, "1 open alert" and the
line "Host is down · since ... · raised by the poller: its last polls failed"
with its **Alert #<id>** link, `19-reason-alert` that alert's page. `02-no-vrf` and `05-vrf` show the same range as two subnets, four hosts
outside the VRF and one in **VRF: BLUE**; `03-ups` the UPS card, its help text
and the battery chart with no CPU or memory chart; `04-nas` the NAS card over
the CPU and memory charts; every tab its own help title and end state;
`09-timeline` the edit of the VRF and the device's up / down change in one
list, `10-timeline-changes` the edit field by field; `14-old-syslog`,
`15-old-qos` and `16-old-certificates` an old tab URL on its new home.

## Gotchas

- A row click right after typing in **Search inventory** can miss: the other
  groups are still on screen. Wait for one group header first (`$ONE`).
- The status card and the charts come from the newest poll: a host that was
  never polled shows "Device #<id>" and the CPU charts, a UPS too.
- The end states above are those of demo hosts that answer no SNMP. On a
  network where 10.0.10.1 is a real device, Interfaces, Routes or the
  Timeline may show data instead; wait for the help title then. With no SNMP
  answer there is no interface row, so the row detail (`?if=`) is not driven
  here; its vitest covers it.
- ACC-A2 is "Down" after the second poll (Settings > Monitoring > Host down
  after (polls)); a second run sees it down at `02-no-vrf` already, so the
  journey does not wait for "Nothing open" there.
- The edits stay (no undo step). A second run passes on the same database.
