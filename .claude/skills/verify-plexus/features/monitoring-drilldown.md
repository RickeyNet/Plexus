# Monitoring drill-down (MC-19)

The Monitoring Clarity & Drill-down backlog (`DONE.md`, guide
`agent-index/frontend/monitoring-ux.md`) seen working: from every surface of
the guide's map a click on a device or monitored thing lands on its detail,
which says why it is listed; every moved tab and old URL lands on its new
home; two surfaces from the keyboard only; a read-only user and a user scoped
to one group. One journey per Monitoring tab and the Dashboard here; the
device page's own journey is [device-page.md](device-page.md), the tab bars'
[monitoring-tabs.md](monitoring-tabs.md).

## Sub-features

- Rule 1: every device name opens `/devices/<id>` (`DeviceLink`); a probe or
  path test alert on a device opens the probe or path test too
  (`alertCheckLink`, `pages/Monitoring/helpers.ts`).
- Rule 2: each listed row carries its reason line (`lib/healthReason.ts` and
  the per-surface writers named in the guide's Decisions).
- Rule 4: an access point (`?ap=`), certificate (`?cert=`), event
  (`?event=`), availability host (`?host=`), integration entity
  (`?entity=`), service, probe, path test (`?service=`, `?probe=`,
  `?path_test=`) and DHCP pool (`?pool=`) open a detail with a URL.
- Rule 5: Right now and Needs attention counts open the list they count.
- Rule 7: Back (the page's button or the browser) returns to the same
  filtered list; Escape or Close drops only the detail parameter.
- Rule 8: cards and rows open with Enter or Space; a dialog takes focus,
  Escape closes it from any control in it, focus returns to the row.
- Rule 9: the server refuses a write the user may not make; a scoped user
  sees only their groups' devices and nothing of another group's.

## How to get to it (user POV)

**Observe > Monitoring**, any tab; the **Dashboard**; a device page.

## Seed

A fresh database (16 demo hosts), then, from the repo root:

```
.venv/Scripts/python.exe .claude/skills/verify-plexus/features/monitoring-drilldown-seed.py http://127.0.0.1:<api>
<psql> -h 127.0.0.1 -p <pg> -U plexus -d <db> -v ON_ERROR_STOP=1 -f .claude/skills/verify-plexus/features/monitoring-drilldown.sql
<psql> -h 127.0.0.1 -p <pg> -U plexus -d <db> -v ON_ERROR_STOP=1 -f .claude/skills/verify-plexus/features/device-page.sql
```

[monitoring-drilldown-seed.py](monitoring-drilldown-seed.py) (API, as the
dev admin): the demo Meraki and Cato sources, a manual certificate on
WAN-RTR1 ending in 5 days, a ping probe on WAN-RTR1 to 192.0.2.80 (fails:
a probe alert on a device), a path test, a service of WAN-RTR1 and the
probe, an uptime SLA target on WAN Routers, users `reader` and `wanops`
(password `journey-pass-123`), two polls and an SLA evaluation.
[monitoring-drilldown.sql](monitoring-drilldown.sql): a syslog message and a
trap from WAN-RTR1, IDS events on WAN-RTR1 and CORE-SW1, and a metric rule on
WAN-RTR2 with one open alert. `device-page.sql` adds the maintenance window
the headers show.

## Driving it with drive.py

Each journey is its own run (each signs in). `PYTHONUTF8=1` lets drive.py
print the `←` of "← Back". The ids (`/devices/16` WAN-RTR2, `/devices/15`
WAN-RTR1, `/devices/1` CORE-SW1, `?rule=1`, `cert=manual:1`, `?event=1`) are
those of a fresh database seeded as above.

### Devices: list, access point, certificate

```
T='[aria-label="Monitoring sections"]'; H='[aria-label="Device health"]'; V='[aria-label="Device views"]'
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-devices --viewport 1500x1200 --timeout 60 \
  --goto '/monitoring?problems=1' --wait-text "WAN-RTR2" --wait-text "Host is down · since" --wait-text "raised by the poller" --shot 01-devices-problems \
  --click 'a[href="/devices/16"]' --wait-url /devices/16 --wait-text "$H >> Down" --wait-text "$H >> Host is down" --shot 02-device-page \
  --click-text "← Back" --wait-url '/monitoring?problems=1' --wait-text "WAN-RTR2" --shot 03-back-to-list \
  --click-text "$V >> Wireless" --wait-url /monitoring/devices/wireless --click-text '[aria-label="Filter by state"] >> Down' --wait-url 'state=down' \
  --click 'table[aria-label="Access points"] tbody tr' --wait-url 'ap=' --wait-text '[role=dialog] >> Why' --wait-text '[role=dialog] >> controller reports "offline"' --shot 04-ap-detail \
  --press Escape --assert "!new URLSearchParams(location.search).has('ap')" --wait-url 'state=down' --shot 05-ap-closed \
  --click-text "$V >> Certificates" --wait-url /monitoring/devices/certificates --wait-text "Journey portal cert" --wait-text "critical window" \
  --click 'table[aria-label="Certificates"] tbody tr' --wait-url 'cert=manual' --wait-for '[role=dialog]' --shot 06-cert-detail \
  --click '[role=dialog] a[href="/devices/15"]' --wait-url /devices/15 --wait-text "$H >> Health" --shot 07-cert-device
```

Proof: `01` the problems list with each card's reason line; `02` its device page, the health header first; `03` **Back** on the same filtered list; `04` a down access point's detail with **Why**; `05` Escape drops `?ap=`, the filter kept; `06` the certificate's detail (why: 4 days, critical window); `07` its device.

### Alerts: reason line, probe and device

```
H='[aria-label="Device health"]'
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-alerts --viewport 1500x1200 --timeout 60 \
  --goto /monitoring/alerts --wait-text "Acknowledge page (" --wait-text "Host is down · since" --wait-text "raised by the poller" --shot 01-alerts \
  --click 'section[aria-label="Right now"] a[href="/monitoring?problems=1"]' --wait-url '/monitoring?problems=1' --wait-text "WAN-RTR2" --shot 02-right-now-count \
  --goto '/monitoring/alerts?source=probe' --wait-text "Journey portal probe" --wait-text "raised by" --shot 03-probe-source \
  --click 'a[href^="/monitoring/services/probes?probe="]' --wait-url '/monitoring/services/probes?probe=' --wait-text '[role=dialog] >> Journey portal probe' --shot 04-probe-detail \
  --goto '/monitoring/alerts?source=probe' --wait-text "Journey portal probe" --click 'a[href^="/monitoring/alerts/"][title]' --wait-url '/monitoring/alerts/' \
  --wait-text "What raised it" --wait-text "Open Probe Journey portal probe" --shot 05-alert-detail \
  --click-text "Open Probe Journey portal probe" --wait-url 'probe=' --wait-for '[role=dialog]' \
  --goto '/monitoring/alerts?source=device' --wait-text "WAN-RTR2" --click '.card a[href="/devices/16"]' --wait-url /devices/16 --wait-text "$H >> Host is down" --shot 06-device
```

Proof: `01` the list, every row with its reason line; `02` Right now's count opens the list it counts; `03` a probe alert raised on WAN-RTR1 names the device **and** the probe; `04` the probe link opens the probe's detail; `05` the alert page offers **Open Probe Journey portal probe** beside **Open device**; `06` a device alert's name opens the device page.

### Events: syslog, trap, security

```
H='[aria-label="Device health"]'; E='[aria-label="Event views"]'
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-events --viewport 1500x1200 --timeout 60 \
  --goto /monitoring/events --wait-text "(journey)" --shot 01-events \
  --click 'tr.row-clickable' --wait-url 'event=' --wait-for '[role=dialog]' --wait-text '[role=dialog] >> (journey)' --wait-text '[role=dialog] >> Interface flapping' --shot 02-event-detail \
  --press Escape --assert "!new URLSearchParams(location.search).has('event')" \
  --click 'tr.row-clickable a[href="/devices/15"]' --wait-url /devices/15 --wait-text "$H >> Health" --shot 03-sender-device \
  --goto /monitoring/events --wait-text '(journey)' --fill 'select[id$="-type"]=trap' --wait-url 'type=trap' --wait-text 'linkDown GigabitEthernet0/2' --click 'tr.row-clickable td:nth-child(5)' --wait-url 'event=' --wait-text '[role=dialog] >> SNMP trap' --shot 03b-trap-detail --press Escape \
  --goto /monitoring/events/security --wait-text "Journey port sweep" --shot 04-security \
  --click 'tr.row-clickable' --wait-url 'event=' --wait-for '[role=dialog]' --wait-text '[role=dialog] >> Journey port sweep' --shot 05-ids-detail \
  --press Escape --assert "!new URLSearchParams(location.search).has('event')" --click 'tr.row-clickable a[href="/devices/1"]' --wait-url /devices/1 --wait-text "$H >> Health" --shot 06-ids-device
```

Proof: `02` a syslog message's detail with the rule that matched; Escape closes it; `03` the sender opens its device; `03b` a trap (Type: SNMP Trap); `05` an IDS event's detail, `06` its device.

### Keyboard only (Devices cards, Events and Security rows, Availability rows)

```
H='[aria-label="Device health"]'
CARD='[aria-label="Open device page of WAN-RTR2"]'
ACT="document.activeElement"
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-keyboard --viewport 1500x1200 --timeout 60 \
  --goto '/monitoring?problems=1' --wait-for "$CARD" --eval "(document.querySelector('$CARD').focus(), $ACT.getAttribute('aria-label'))" --shot 01-card-focused \
  --press Enter --wait-url /devices/16 --wait-text "$H >> Host is down" --shot 02-card-enter-device \
  --goto '/monitoring?problems=1' --wait-for "$CARD" --eval "(document.querySelector('$CARD').focus(), 1)" --press Tab \
  --assert "$ACT.getAttribute('href') === '/devices/16' && $ACT.textContent === 'WAN-RTR2'" --press Enter --wait-url /devices/16 --wait-text "$H >> Health" \
  --goto /monitoring/events --wait-text "(journey)" --eval "(document.querySelector('tr.row-clickable').focus(), $ACT.tagName)" --shot 03-row-focused \
  --press Enter --wait-url 'event=' --wait-text '[role=dialog] >> Interface flapping' --assert "!!$ACT.closest('[role=dialog]')" --shot 04-row-enter-detail \
  --assert "$ACT.matches('[role=dialog] a[href=\"/devices/15\"]')" \
  --press Escape --assert "!new URLSearchParams(location.search).has('event') && !document.querySelector('[role=dialog]')" \
  --assert "$ACT.matches('tr.row-clickable')" --shot 05-escape-focus-back \
  --goto /monitoring/events/security --wait-text "Journey port sweep" --eval "(document.querySelector('tr.row-clickable').focus(), 1)" \
  --press Space --wait-url 'event=' --wait-text '[role=dialog] >> Journey port sweep' --press Escape --assert "!new URLSearchParams(location.search).has('event')" --shot 06-security-space-escape \
  --goto /monitoring/availability --wait-text "Outages in the last 7 days" --eval "(document.querySelector('tr.row-clickable').focus(), 1)" \
  --press Enter --wait-url 'host=' --wait-for '[role=dialog]' --shot 07-availability-enter --press Escape --assert "!new URLSearchParams(location.search).has('host')"
```

Proof: A card and a row take focus (the `.focus()` call stands in for tabbing there: the tab order is not a stable handle); Enter opens the device page or the detail, Tab from a card reaches its name link, focus lands inside a dialog on its first control (the sender link), Escape closes it **with focus on that link** and focus goes back to the row; Space opens a Security row.

### Availability & SLA: state, outages, entity, SLA miss

```
H='[aria-label="Device health"]'; A='[aria-label="Availability and SLA views"]'
STATE="(() => { const t = document.querySelector('table'); const i = [...t.querySelectorAll('thead th')].findIndex(th => th.textContent.trim().startsWith('State')); const c = [...t.querySelectorAll('tbody tr')].map(r => (r.children[i]?.textContent || '').trim().toLowerCase()); return i >= 0 && c.length > 0 && !c.includes('unknown') && c.includes('down'); })()"
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-availability --viewport 1500x1200 --timeout 60 \
  --goto /monitoring/availability --wait-text "Outages in the last 7 days" --wait-text "table >> Down" --assert "$STATE" --shot 01-devices-state \
  --click 'tr.row-clickable:has(a[href="/devices/16"]) td:nth-child(3)' --wait-url 'host=16' --wait-for '[role=dialog]' --wait-text '[role=dialog] >> WAN-RTR2' --shot 02-host-detail \
  --press Escape --assert "!new URLSearchParams(location.search).has('host')" \
  --click 'tr.row-clickable a[href="/devices/16"]' --wait-url /devices/16 --wait-text "$H >> Health" --shot 03-device \
  --goto '/monitoring/availability/integrations?state=down' --wait-for '#topo-avail-search' --wait-text "Cato reports the device" \
  --click 'tr.row-clickable' --wait-url 'entity=' --wait-text 'section[aria-label="State"] >> reports' --wait-text 'section[aria-label="Outages"] >> Ongoing' --shot 04-entity-detail \
  --press Escape --assert "!new URLSearchParams(location.search).has('entity')" --wait-url 'state=down' \
  --click-text "$A >> SLA" --wait-url /monitoring/availability/sla --wait-text "below the target 99.900% of Journey WAN uptime" --shot 05-sla \
  --click 'tr.row-clickable:has(a[href="/devices/16"]) td:nth-child(2)' --wait-url 'host=16' --wait-for '[role=dialog]' --wait-text '[role=dialog] >> Journey WAN uptime' --shot 06-sla-detail \
  --click '[role=dialog] a[href="/devices/16"]' --wait-url /devices/16 --wait-text "$H >> SLA target Journey WAN uptime" --shot 07-sla-device
```

Proof: `01` the State column says Down (not Unknown) for a device with an ongoing outage (the table also has an Unknown column, the time without a poll, so the check reads the State cells only); `02` a row opens `?host=` with its outages and state changes; `04` an integration entity's view (state, why, outages, related alerts); `05` the missed SLA target's line; `06` its detail; `07` the device's header names the SLA target.

### Services: service, probe, path test

```
H='[aria-label="Device health"]'; V='[aria-label="Service monitoring"]'
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-services --viewport 1500x1200 --timeout 60 \
  --goto /monitoring/services --wait-text "Journey WAN service" --wait-text "Required member WAN-RTR1 down" --shot 01-services \
  --click 'tr.row-clickable td:nth-child(3)' --wait-url 'service=' --wait-for '[role=dialog]' --wait-text '[role=dialog] >> Required member' --shot 02-service-detail \
  --press Escape --assert "!new URLSearchParams(location.search).has('service')" \
  --click-text "$V >> Probes" --wait-url /monitoring/services/probes --wait-text "failed checks in a row (alerts at 2)" --shot 03-probes \
  --click 'tr.row-clickable td:nth-child(3)' --wait-url 'probe=' --wait-for '[role=dialog]' --wait-text '[role=dialog] >> timeout' --shot 04-probe-detail \
  --click '[role=dialog] a[href="/devices/15"]' --wait-url /devices/15 --wait-text "$H >> Probe Journey portal probe" --shot 05-probe-device \
  --click-text "$H >> Probe Journey portal probe" --wait-url 'probe=' --wait-for '[role=dialog]' --shot 06-reason-to-probe \
  --goto /monitoring/services/path-tests --wait-text "Journey to DC" --wait-text "Error since" \
  --click 'tr.row-clickable td:nth-child(2)' --wait-url 'path_test=' --wait-for '[role=dialog]' --wait-text '[role=dialog] >> Linux' --shot 07-path-test-detail
```

Proof: `01` the service's why (which member is down); `02` its detail; `04` the probe's detail; `05` the probe's device page lists the probe as a reason; `06` that reason opens the probe; `07` the path test's detail (on Windows it says path tests need Linux).

### Capacity: a DHCP pool over its threshold

```
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-capacity --viewport 1500x1200 --timeout 60 \
  --goto /monitoring/capacity --wait-text "h2.page-title >> Monitoring" --wait-text "at or over the critical 95%" --shot 01-capacity \
  --fill-label 'Level:=critical' --wait-url 'dhcp_level=' --count 'tr.row-clickable=1' --shot 02-critical-filter \
  --click 'tr.row-clickable td:nth-child(4)' --wait-url 'pool=' --wait-text '10.2.10.0/24 on Branch-Atlanta-MX' --wait-text 'History:' --shot 03-pool-detail \
  --eval '(history.back(), 1)' --assert "!new URLSearchParams(location.search).has('pool')" --wait-url 'dhcp_level=' --shot 04-back-filtered
```

Proof: `01` the critical pool with its reason; `02` the Level filter in the URL; `03` the pool's history; `04` Back keeps the filter.

### Configure: a rule's open alerts

```
H='[aria-label="Device health"]'; C='[aria-label="Monitoring configuration"]'
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-configure --viewport 1500x1200 --timeout 60 \
  --goto '/monitoring/configure?kind=metric' --wait-text "Journey packet loss" --wait-text "1 open" --wait-text "Device: WAN-RTR2" --shot 01-rule-count \
  --click 'a[href="/monitoring/alerts?rule=1"]' --wait-url '/monitoring/alerts?rule=1' --wait-text 'Rule: Journey packet loss' --wait-text "packet_loss_pct" --shot 02-alerts-by-rule \
  --click 'a[href^="/monitoring/alerts/"][title]' --wait-url '/monitoring/alerts/' --wait-text "What raised it" --wait-text "Journey packet loss" --shot 03-alert-detail \
  --click-text ".page-header-actions >> Open device" --wait-url /devices/16 --wait-text "$H >> Journey packet loss" --shot 04-device-reason \
  --goto '/monitoring/configure?kind=metric' --wait-text "Device: WAN-RTR2" --click-text "WAN-RTR2" --wait-url /devices/16 --wait-text "$H >> Health" --shot 05-rule-device \
  --goto /monitoring/configure/sla-targets --wait-text "Journey WAN uptime" --shot 06-sla-targets \
  --goto '/monitoring/configure?kind=syslog' --wait-text "Interface flapping" --shot 07-syslog-rules
```

Proof: `01` the rule with **1 open** and its device; `02` the count opens Alerts by rule; `03` the alert; `04` the device's header names the rule; `05` the rule's device link.

### Dashboard: counts, devices, integrations, alerts

```
H='[aria-label="Device health"]'
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-dashboard --viewport 1500x1200 --timeout 60 \
  --goto / --wait-text "h2.page-title >> Dashboard" --wait-text "Needs attention" --wait-text "raised by the poller" --shot 01-dashboard \
  --click 'a[href="/?devices=critical#dashboard-devices"]' --wait-url 'devices=critical' --wait-for '#dashboard-devices' --wait-text '#dashboard-devices >> Critical / Down' --assert "Math.abs(document.querySelector('#dashboard-devices').getBoundingClientRect().top) < 400" --shot 02-count-filtered \
  --click '#dashboard-devices a[href="/devices/16"]' --wait-url /devices/16 --wait-text "$H >> Host is down" --shot 02b-tile-device \
  --goto / --wait-text "Needs attention" --click 'a[href="/devices/14"]' --wait-url /devices/14 --wait-text "$H >> Host is down" --shot 03-needs-attention-device \
  --goto / --wait-text "Needs attention" --click 'a[href^="/monitoring/availability/integrations?entity=cato"]' --wait-url 'entity=cato' \
  --wait-text 'section[aria-label="State"] >> Cato reports' --shot 04-integration-entity \
  --goto / --wait-text "Active Alerts" --click-text "Probe 'Journey portal probe' is down" --wait-url /monitoring/alerts/ --wait-text "What raised it" --wait-text "Open Probe Journey portal probe" --shot 05-active-alert
```

Proof: `02` a Needs attention count opens the devices panel filtered, scrolled to it; `02b` a tile opens its device; `03` a device named in Needs attention; `04` an integration item opens its entity view; `05` an Active Alerts row opens the alert.

### Inventory: a host row mounted by scrolling

On a scratch database, run once to add a group of 60 invented hosts with
polling off. Use the list itself rather than searching for the last host: the
point is to mount a row by scrolling its group's table.

```
FIRST='tr:has(input[aria-label="Select journey-switch-01.example.com"])'
LAST='tr:has(input[aria-label="Select journey-switch-60.example.com"])'
LINK="$LAST a[href^=\"/devices/\"]"
CLOSE='[aria-label="Close host details"]'
SEED='(async () => {
  const {csrf_token} = await (await fetch("/api/auth/status")).json();
  const post = async (path, body) => {
    const r = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf_token}, body: JSON.stringify(body)});
    if (!r.ok) throw new Error(path + ": " + r.status);
    return r.json();
  };
  const {id} = await post("/api/inventory", {name: "Journey switches", monitoring_mode: "off"});
  return post("/api/inventory/" + id + "/hosts/bulk", {hosts: Array.from({length: 60}, (_, i) => ({
    hostname: "journey-switch-" + String(i + 1).padStart(2, "0") + ".example.com", ip_address: "192.0.2." + (i + 1),
  }))});
})()'
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-inventory-rows --viewport 1500x1050 --timeout 35 \
  --eval "$SEED" --goto /inventory --wait-for "$FIRST" --assert "!document.querySelector('$LAST')" \
  --eval "(document.querySelector('$FIRST').closest('table').parentElement.scrollTop = 1e6)" \
  --wait-for "$LAST" --assert "!document.querySelector('$FIRST')" --shot 01-virtualized-row \
  --eval "(document.querySelector('$LAST').focus(), 1)" --assert "document.activeElement.matches('$LAST')" --press Enter \
  --wait-for "$CLOSE" --wait-text 'h3 >> journey-switch-60.example.com' \
  --assert "document.querySelector('$LAST').getAttribute('aria-current') === 'true'" --shot 02-keyboard-panel \
  --click "$CLOSE" --assert "!document.querySelector('$CLOSE')" \
  --assert "document.querySelector('$LINK').textContent === 'journey-switch-60.example.com' && (sessionStorage.setItem('journeyDeviceHref', document.querySelector('$LINK').getAttribute('href')), true)" \
  --click "$LINK" --assert "location.pathname === sessionStorage.getItem('journeyDeviceHref')" \
  --wait-text 'journey-switch-60.example.com' --wait-for '[aria-label="Device health"]' --shot 03-device-overview
```

Proof: `01` the last row is mounted only after scrolling, and the first was
unmounted; `02` Enter opens that row's inventory side panel and marks it
selected; `03` the name opens the same device's monitoring Overview directly.

### Topology: Meraki pane, expansion and entity detail

Seed the demo Meraki source with `--post` below (omit that step if the main
seed already added it). Search for its offline appliance and pick the device,
not its uplinks: Enter with no result selected can highlight all matches.

```
SEARCH='[aria-label="Search topology"]'
PANE='aside:has([aria-label="Device details sections"])'
SUMMARY="$PANE details:has(td):first-of-type > summary"
D='[role=dialog][aria-label="Branch-Dallas-MX — Device"]'; F='[aria-label="Filter Meraki details"]'
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-meraki-pane --viewport 1500x1050 --timeout 35 \
  --post /api/sources/sample --goto /topology --wait-for "$SEARCH" --fill "$SEARCH=Branch-Dallas-MX" \
  --wait-text "$SEARCH + div >> Branch-Dallas-MX" --press ArrowDown --press Enter \
  --wait-text "$PANE >> Meraki Dashboard data" --wait-text "$PANE >> wired-18-2-11" \
  --wait-text "$PANE >> Open Branch-Dallas-MX: state, why and history" --shot 01-pane \
  --eval "(document.querySelector('$SUMMARY').focus(), 1)" --press Enter --assert "!document.querySelector('$SUMMARY').parentElement.open" \
  --press Enter --assert "document.querySelector('$SUMMARY').parentElement.open" \
  --eval "([...document.querySelectorAll('$PANE button')].find(b => b.textContent.trim() === 'Expand').focus(), 1)" \
  --press Enter --wait-for "$D" --assert "document.activeElement.matches('$D $F')" \
  --fill "$D $F=Firmware" --wait-text "$D >> wired-18-2-11" --absent-text "$D >> Site overview" --shot 02-expanded-filtered \
  --press Escape --assert '!document.querySelector("[role=dialog]")' \
  --assert "document.activeElement.closest('$PANE') && document.activeElement.textContent.trim() === 'Expand'" \
  --wait-text "$PANE >> wired-18-2-11" --absent-text "$PANE >> Site overview" \
  --click "$PANE a[href*=\"entity=meraki\"]" --wait-url '/monitoring/availability/integrations?entity=meraki' \
  --wait-text 'section[aria-label="State"] >> Meraki reports' --shot 03-entity-detail
```

Proof: `01` the map shows the collected Meraki pane; its native section can
be collapsed and reopened with Enter. `02` **Expand** opens a dialog and
focuses its filter. Escape returns focus to **Expand** and leaves the filter
applied in the pane. `03` the entity link opens the monitoring detail with
the reason reported by Meraki.

### Every moved tab and old URL

```
T='[aria-label="Monitoring sections"]'; C='[aria-label="Monitoring configuration"]'; D='[aria-label="Device sections"]'
URL="location.pathname + location.search + location.hash"
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name drill-old-urls --viewport 1500x1200 --timeout 60 \
  --goto '/monitoring/wireless?state=down' --wait-url '/monitoring/devices/wireless?state=down' --wait-text "Branch-Dallas-AP1" --shot 01-wireless \
  --goto '/monitoring/certificates?cert=manual:1' --wait-url '/monitoring/devices/certificates?cert=manual' --wait-text '[role=dialog] >> Journey portal cert' --shot 02-certificates-detail \
  --goto '/monitoring/security?event=1' --wait-url '/monitoring/events/security?event=1' --wait-text '[role=dialog] >> Journey port sweep' --shot 03-security-detail \
  --goto '/monitoring/sla?host=16' --wait-url '/monitoring/availability/sla?host=16' --wait-text '[role=dialog] >> Journey WAN uptime' --shot 04-sla-detail \
  --goto '/monitoring/alerts/vendor?source=meraki' --wait-url '/monitoring/alerts?source=meraki' --wait-for '[aria-label="Filter by source"]' --shot 05-vendor-alerts \
  --goto /monitoring/configure/syslog-rules --wait-url '/monitoring/configure?kind=syslog' --wait-text 'Interface flapping' \
  --goto /monitoring/configure/alert-feeds --wait-url '/monitoring/configure?kind=feed' --wait-for '[aria-label="Cato checks"]' --shot 06-alert-feeds \
  --goto /monitoring/configure/graph-templates --wait-url /monitoring/configure/graphs --assert "location.hash === '#graph-templates'" --wait-for '#graph-templates' \
  --goto /monitoring/configure/host-templates --wait-url /monitoring/configure/graphs --assert "location.hash === '#host-templates'" --wait-for '#host-templates' \
  --goto /monitoring/configure/graph-trees --wait-url /monitoring/configure/graphs --assert "location.hash === '#graph-trees'" --wait-for '#graph-trees' --shot 07-graph-trees \
  --goto /graph-templates --wait-url /monitoring/configure/graphs --wait-text "$C [aria-selected=true] >> Graphs" \
  --goto /monitoring/rules --wait-url /monitoring/configure --wait-text "$C [aria-selected=true] >> Rules" --shot 08-rules \
  --goto /monitoring/suppressions --wait-url /monitoring/configure/suppressions --wait-text "$C [aria-selected=true] >> Suppressions" \
  --goto /monitoring/oid-profiles --wait-url /monitoring/configure/oid-profiles --wait-text "$C [aria-selected=true] >> OID Profiles" \
  --goto /monitoring/routes --wait-url /monitoring/alerts --wait-for '[aria-label="Search alerts"]' \
  --goto '/monitoring/availability?view=outages&days=30' --wait-text 'h3 >> Outages in the last 30 days' --shot 09-old-view \
  --goto '/monitoring/availability?state=down#topology-availability' --wait-url '/monitoring/availability/integrations?state=down' --wait-for '#topo-avail-search' --shot 10-old-integrations \
  --goto /devices/16/alerts --wait-url '/devices/16/timeline?kind=alert' --wait-text "$D [aria-selected=true] >> Timeline" --wait-text "packet_loss_pct" --shot 11-old-alerts-tab \
  --goto /devices/16/syslog --wait-url '/devices/16/timeline?kind=syslog' --wait-text "$D [aria-selected=true] >> Timeline" \
  --goto /devices/16/changelog --wait-url '/devices/16/timeline?kind=change' --wait-text "$D [aria-selected=true] >> Timeline" \
  --goto /devices/16/errors --wait-url /devices/16/interfaces --assert "location.hash === '#errors-qos'" --wait-text "Errors and QoS by interface" \
  --goto /devices/16/qos --wait-url /devices/16/interfaces --assert "location.hash === '#errors-qos'" --wait-text "$D [aria-selected=true] >> Interfaces" --shot 12-old-qos-tab \
  --goto /devices/15/certificates --wait-url /devices/15/hardware --assert "location.hash === '#certificates'" --wait-text "Journey portal cert" --shot 13-old-certificates-tab \
  --goto '/devices/16?tab=alerts' --wait-url '/devices/16/timeline?kind=alert' --wait-text "$D [aria-selected=true] >> Timeline" --shot 14-old-tab-param \
  --eval "$URL"
```

Proof: Every `MOVED_MONITORING_PATHS` entry, the `App.tsx` redirects (`/graph-templates`, `/monitoring/rules`, `/suppressions`, `/oid-profiles`, `/routes`), the old `?view=` and `#topology-availability` links and every `MOVED_DEVICE_TABS` entry (path and `?tab=`) land on their new home with the query and hash kept, a detail parameter still opening its detail.

### A read-only user and a user scoped to one group

```
H='[aria-label="Device health"]'
ACK="(async () => { const s = await (await fetch('/api/auth/status', {credentials: 'include'})).json(); const r = await fetch('/api/monitoring/alerts/' + location.pathname.split('/').pop() + '/acknowledge', {method: 'POST', credentials: 'include', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': s.csrf_token}, body: '{}'}); return r.status === 403; })()"
NAMES="[...new Set((document.querySelector('main').innerText.match(/\b(ACC-[AB]\d|CORE-SW\d|DIST-SW\d|WAN-RTR\d)\b/g) || []))].sort().join(',')"
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --user reader --password journey-pass-123 --name drill-read-only --viewport 1500x1200 --timeout 60 \
  --goto '/monitoring?problems=1' --wait-text "WAN-RTR2" --wait-text "raised by the poller" --shot 01-devices \
  --click 'a[href="/devices/16"]' --wait-url /devices/16 --wait-text "$H >> Host is down" --shot 02-device-page \
  --click-text "$H >> Alert #" --wait-url /monitoring/alerts/ --wait-text "What raised it" --shot 03-alert \
  --absent-text ".page-header-actions >> Acknowledge" --assert "$ACK" \
  --wait-text '[aria-label="Alert summary"] >> Open' --shot 04-ack-refused \
  --goto /monitoring/events/security --wait-text "Journey port sweep" --assert "($NAMES) === 'CORE-SW1,WAN-RTR1'" --shot 05-security-all-groups
STATUS=$?
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --user wanops --password journey-pass-123 --name drill-one-group --viewport 1500x1200 --timeout 60 \
  --goto /monitoring --wait-text "WAN-RTR1" --count '[aria-label^="Open device page of"]=2' --assert "($NAMES) === 'WAN-RTR1,WAN-RTR2'" --shot 01-devices \
  --goto /monitoring/alerts --wait-text "Host is down · since" --assert "($NAMES) === 'WAN-RTR1,WAN-RTR2'" --shot 02-alerts \
  --click '.card a[href="/devices/15"]' --wait-url /devices/15 --wait-text "$H >> Host is down" --wait-text "$H >> Probe Journey portal probe" --shot 03-device-in-scope \
  --goto /monitoring/events/security --wait-text "Journey port sweep" --assert "($NAMES) === 'WAN-RTR1'" --shot 04-security-scoped \
  --goto /monitoring/availability --wait-text "Outages in the last 7 days" --assert "($NAMES) === 'WAN-RTR1,WAN-RTR2'" --shot 05-availability-scoped \
  --goto / --wait-text "h2.page-title >> Dashboard" --wait-text "Needs attention" --assert "($NAMES) === 'WAN-RTR1,WAN-RTR2'" --shot 06-dashboard-scoped \
  --goto /devices/1 --wait-text "$H >> Health not available" --wait-text "Device #1" --absent-text "CORE-SW1" --wait-text "Poll history not available" --shot 07-device-out-of-scope
exit $(( STATUS || $? ))
```

Proof: `reader` (every group, read only, no `monitoring.write`) follows the same drill-down; the alert page offers no **Acknowledge** (write controls are shown only with `monitoring` Modify), the server refuses the acknowledge request itself with 403 (`$ACK`, the request the button would send) and the alert stays Open (`04`). `wanops` (WAN Routers only) sees only WAN-RTR1 and WAN-RTR2 on Devices, Alerts, Security, Availability and the Dashboard; another group's device page says "Health not available" and "Poll history not available" and names no device (`07`).

## Gotchas

- The demo hosts are pinged from your machine: a host that answers on your
  network (ACC-A1 did here) is up and raises no alert. The journeys use
  WAN-RTR1 and WAN-RTR2; if those answer, pick two that do not.
- A down host's polls evaluate no metric rule, so the rule's alert comes
  from the SQL seed, and the escalation loop may raise it to critical.
- Events opens on Type Syslog: a trap shows under Type SNMP Trap.
- Path tests need a Linux server; on Windows a run ends in "error" with that
  reason, which is the why the detail shows.
- `--wait-text` on the probe's failed-check count: the number grows every
  minute; wait for "failed checks in a row (alerts at 2)".
- A detail opens from a row click on a cell, not on a link inside it:
  `--click 'tr.row-clickable td:nth-child(N)'`.
- The read-only user's run records the 403 of the refused acknowledge request and a
  403 on `/api/ipam/address/...` (no IPAM feature); the scoped user's the
  404s of another group's device page and 403s of features it lacks. Any
  other HTTP error is worth a look.
- Defects found on 2026-12-12 and fixed: Escape did not close the Events and
  Security details while focus was on a link in them (`EventParts.tsx`
  stopped every key); the Availability state read "Unknown" beside an
  ongoing outage (`get_availability_summary` returned the inventory status);
  a probe alert on a device did not open its probe; another group's device
  page showed "Failed to load poll history: 404". Write controls shown to
  a read-only user: fixed since (the journey checks the control is absent).
