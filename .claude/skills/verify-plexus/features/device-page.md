# Device page

`/devices/<host id>`: one inventory host's newest poll, its vendor status
card (an APC UPS, a Synology NAS), the IPAM subnet that holds it, and twelve
tabs. Source, under `netcontrol/static/frontend/src/`:
`pages/DeviceDetail/DeviceDetail.tsx` (tabs, help text, subnet card, Overview
charts), `DeviceInfoBar.tsx`, `UpsStatusCard.tsx`, `SynologyStatusCard.tsx`,
`api/deviceDetail.ts`. Routes: `/api/monitoring/polls/{host_id}/history`
(`device_type` picks the status card and the charts, `vrf_name` the subnet),
`/api/monitoring/hosts/{host_id}/vendor-status`, `/api/ipam/address/{ip}`.

## Sub-features

- Info bar: Hostname, IP, **Type** (the device type), Liveness, CPU, Memory,
  Interfaces, Uptime, Last Poll.
- Status card of a UPS (UPS output, Battery, Runtime left, UPS model) or a NAS.
- Subnet card: the most specific subnet in the host's VRF, a "VRF: <name>"
  badge, "Utilization: 0% (used/total)"; the subnet links to `/ipam?q=<subnet>`.
- Tab bar `[aria-label="Device sections"]`: Overview, Interfaces, Interface
  Errors, Flow, Routes, Alerts, Compliance, Syslog, QoS, Hardware,
  Certificates, Changelog. The tab is not in the URL.
- Each tab opens with its own help banner, by title. Overview: "Device Health
  at a Glance" over CPU, memory, response time and packet loss; for a UPS,
  "UPS Health at a Glance" over battery, load, runtime, voltage, frequency,
  temperature, response time and packet loss.

## How to get to it (user POV)

**Assets > Inventory**, click a host's row, **Open device page**; or
**Detail** on **Monitoring > Devices**.

## Driving it with drive.py

Seed: the demo hosts of a fresh database, and [device-page.sql](device-page.sql)
for the vendor state, as no UPS or NAS answers SNMP here. `<psql>` is the one
of your Postgres.

The journey edits three hosts as a user (ACC-A1 into VRF blue, WAN-RTR1 to a
UPS, WAN-RTR2 to a NAS), polls, opens their pages and ACC-A2's (the same range
outside the VRF), then every tab:

```
Q='[aria-label="Search inventory"]'; ONE='input[aria-label^="Select all hosts in"]=1'
T='[aria-label="Device sections"]'; GONE="!document.querySelector('[role=dialog]')"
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
  --wait-text "10.0.10.0/24" --wait-text "(4/254)" --absent-text "VRF:" --shot 02-no-vrf \
  --goto /inventory --fill "$Q=WAN-RTR1" --count "$ONE" --click "$(row WAN-RTR1)" --click-text "Open device page" \
  --wait-text "UPS Health at a Glance" --wait-text "apc_ups" --wait-text "Smart-UPS 1500" --wait-text "Battery Capacity %" \
  --wait-for canvas --absent-text "CPU %" --shot 03-ups \
  --goto /inventory --fill "$Q=WAN-RTR2" --count "$ONE" --click "$(row WAN-RTR2)" --click-text "Open device page" \
  --wait-text "synology_dsm" --wait-text "DS1621+" --wait-text "Device Health at a Glance" --wait-text "CPU %" --shot 04-nas \
  --goto /inventory --fill "$Q=ACC-A1" --count "$ONE" --click "$(row ACC-A1)" --click-text "Open device page" \
  --wait-text "VRF: blue" --wait-text "(1/254)" --shot 05-vrf \
  --click-text "$T >> Interfaces" --wait-text "Per-Interface Metrics" --wait-text "No circuit terminates" --shot 06-interfaces \
  --click-text "$T >> Interface Errors" --wait-text "Interface Error Trending" --wait-text "No interface error data" --shot 07-errors \
  --click-text "$T >> Flow" --wait-text "has not been seen as a flow exporter" --shot 08-flow \
  --click-text "$T >> Routes" --wait-text "Watched prefixes" --wait-text "No net change in this window" --shot 09-routes \
  --click-text "$T >> Alerts" --wait-text "Open Alerts on This Device" --shot 10-alerts \
  --click-text "$T >> Compliance" --wait-text "No compliance data for this device" --shot 11-compliance \
  --click-text "$T >> Syslog" --wait-text "No syslog events for this device" --shot 12-syslog \
  --click-text "$T >> QoS" --wait-text "No QoS classes" --shot 13-qos \
  --click-text "$T >> Hardware" --wait-text "No hardware changes recorded" --shot 14-hardware \
  --click-text "$T >> Certificates" --wait-text "TLS Certificates of This Device" --shot 15-certificates \
  --click-text "$T >> Changelog" --wait-text "vrf_name" --shot 16-changelog \
  --click-text "10.0.10.0/24" --wait-url "/ipam?q=" --wait-for '[aria-label="Search subnets"]' --assert "document.querySelector('[aria-label=\"Search subnets\"]').value==='10.0.10.0/24'" --shot 17-ipam
```

Proof: `02-no-vrf` and `05-vrf` show the same range as two subnets, four hosts
outside the VRF and one in **VRF: BLUE**; `03-ups` the UPS card, its help text
and the battery chart with no CPU or memory chart; `04-nas` the NAS card over
the CPU and memory charts; every tab its own help title and end state.

## Gotchas

- A row click right after typing in **Search inventory** can miss: the other
  groups are still on screen. Wait for one group header first (`$ONE`).
- The status card and the charts come from the newest poll: a host that was
  never polled shows "Device #<id>" and the CPU charts, a UPS too.
- The end states above are those of demo hosts that answer no SNMP. On a
  network where 10.0.10.1 is a real device, Interfaces, Routes or Alerts may
  show data instead; wait for the help title then.
- The edits stay (no undo step). A second run passes on the same database.
