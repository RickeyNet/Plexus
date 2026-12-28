# Alerting and collection screens

The screens the alerting and collection work added: the **Incidents** card on
Monitoring > Alerts and an incident's page, the Events volume chart and saved
searches, Baseline rules under Configure > Rules, a metric rule's **Test
rule**, Capacity's Interface Utilization Estimates, REST pollers, MIBs and
the SNMP walk under Configure > OID Profiles, an interface's **Polling
choices** on the device page, Settings > Notifications (Routing rules,
Escalation policies, On-call rotations), Settings > Discovery (Discovery
crawl), the Streaming telemetry receiver and the new Settings > Monitoring
fields. Source (under `netcontrol/static/frontend/src/pages/`):
`Monitoring/{IncidentsPanel,IncidentDetail,EventsTab,EventSavedSearches,EventVolumeChart,BaselineRulesTab,RulesTab,RuleTestResults,InterfaceCapacityPanel,RestPollersPanel,MibsPanel,OidWalkPanel}.tsx`,
`DeviceDetail/InterfacePollingCell.tsx`,
`Settings/{NotificationRoutesSection,EscalationPoliciesSection,DiscoveryCrawlSection,EventReceiversTab,MonitoringTab}.tsx`.
User guides: `docs/monitoring.md`, `docs/alert-notification-channels.md`,
`docs/discovery.md`.

## Sub-features

- Incidents card `[aria-label="Incidents"]` ("N open", Open / Resolved): one
  line per incident, which opens `/monitoring/incidents/<id>` (its title,
  "N alerts on N devices", what grouped it, root cause, site, its alerts).
- Events: "Kept N days", **Events per day by severity**, **Top senders**,
  **Save current** (a name, **Save search**) into the Saved search list.
- Configure > Rules: Kind Baseline rules (**+ New Baseline Rule**); the rule
  form's **Test rule** ("Would (not) have fired ... in the last N h").
- Capacity: **Interface Utilization Estimates** (empty until two days of
  daily interface history).
- Configure > OID Profiles: **REST pollers**, **MIBs** (upload), **SNMP walk**.
- Device > Interfaces: the **Polling** column of the interface tables (**Mute** and tickboxes for several; only
  once the device has interface data).
- Settings > Notifications: **Add Routing Rule** (disabled until a channel
  exists), Escalation policies, On-call rotations.
- Settings > Discovery: **Discovery crawl**, **Crawl finds**.
- Settings > Syslog & Traps: **Streaming telemetry** (TCP port 57500).
- Settings > Monitoring: Status poll interval, Syslog and trap retention,
  Group alerts into incidents.

## How to get to it (user POV)

**Observe > Monitoring** and its tabs; **Settings** for the settings pages;
a device's page, Interfaces tab.

## Seed

A fresh database (16 demo hosts), then, from the repo root, in this order:

```
<psql> -h 127.0.0.1 -p <pg> -U plexus -d <db> -v ON_ERROR_STOP=1 -f .claude/skills/verify-plexus/features/alerting-collection.sql
.venv/Scripts/python.exe .claude/skills/verify-plexus/features/monitoring-drilldown-seed.py http://127.0.0.1:<api>
<psql> -h 127.0.0.1 -p <pg> -U plexus -d <db> -v ON_ERROR_STOP=1 -f .claude/skills/verify-plexus/features/monitoring-drilldown.sql
.venv/Scripts/python.exe .claude/skills/verify-plexus/features/alerting-collection-seed.py http://127.0.0.1:<api>
```

[alerting-collection.sql](alerting-collection.sql): a site holding WAN-RTR1
and WAN-RTR2, and interface samples of WAN-RTR2. The drill-down seed's two
polls then raise both routers' host down alerts at that site: one incident,
"<router> down at Journey WAN site", which also takes the site's other
alerts of the seed (probe, certificate, SLA: about six alerts on two
devices). The drill-down SQL brings a syslog message and a trap for Events.
[alerting-collection-seed.py](alerting-collection-seed.py): one webhook
channel.

## Driving it with drive.py

```
I='[aria-label="Incidents"]'
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name alerting-collection --viewport 1500x1400 --timeout 60 \
  --goto /monitoring/alerts --wait-text "$I >> 1 open" --shot 01-incidents-card \
  --wait-text "$I >> down at Journey WAN site" --click "$I a[href^=\"/monitoring/incidents/\"]" --wait-url /monitoring/incidents/ \
  --wait-text "alerts on 2 devices" --wait-text "WAN-RTR1" --wait-text "WAN-RTR2" --shot 02-incident-page \
  --goto /monitoring/events --wait-text "Events per day by severity" --wait-text "Top senders" --wait-text "Kept 30 days" \
  --click-text "Save current" --fill 'input[placeholder="e.g. Core switch errors"]=Journey saved search' \
  --click-text "Save search" --wait-text "Journey saved search" --shot 03-events-saved-search \
  --fetch /api/metrics/event-searches \
  --goto '/monitoring/configure?kind=baseline' --wait-text "+ New Baseline Rule" --shot 04-baseline-rules \
  --goto '/monitoring/configure?kind=metric' --click-text "+ New Rule" \
  --wait-text "[role=dialog] >> Test rule" --click-text "[role=dialog] >> Test rule" --wait-text "[role=dialog] >> in the last 24 h" --shot 05-rule-test --press Escape \
  --goto /monitoring/capacity --wait-text "Interface Utilization Estimates" --wait-text "No interface history to estimate from yet." --shot 06-capacity \
  --goto /monitoring/configure/oid-profiles --wait-text "REST pollers" --wait-text "MIBs" --wait-text "SNMP walk" --shot 07-oid-profiles \
  --goto /devices/16/interfaces --wait-text "Polling" --shot 08-polling-column \
  --goto /settings/notifications --wait-text "Add Routing Rule" --wait-text "Escalation policies" --wait-text "On-call rotations" \
  --click-text "Add Routing Rule" --wait-text "[role=dialog] >> New Routing Rule" --shot 09-routing-rule-form --press Escape \
  --goto /settings/discovery --wait-text "Discovery crawl" --wait-text "Crawl finds" --shot 10-discovery-crawl \
  --goto /settings/event-receivers --wait-text "Streaming telemetry" --wait-text "TCP port 57500" --shot 11-telemetry-receiver \
  --goto /settings/monitoring --wait-text "Status poll interval (s)" --wait-text "Syslog and trap retention (days)" --wait-text "Group alerts into incidents" --shot 12-monitoring-settings
```

Proof: the incident of the two routers on the card and its page with the
site's alerts, the event volume and a saved search kept (the API lists it), the
Baseline rules kind, a rule Test answered in the form, the capacity
estimates' empty state, the custom poller panels, the Polling column on a
device with interface data, the routing rule form, the crawl, the telemetry
receiver and the new monitoring settings; no "Failed to load".

## Gotchas

- Incidents group a site's alerts (or the alerts behind a down device): the
  demo hosts have no site, so without the SQL seed every host down alert
  stands alone and the card shows no incident. The SQL must run before the
  polls that raise the alerts; an alert raised earlier joins no incident.
- **Add Routing Rule** is disabled while no notification channel exists.
- Test the rule from **+ New Rule**, not from Edit on the drill-down seed's
  rule: that rule's metric (`packet_loss_pct`, put in by SQL) is not one
  the rule API takes, so its Test answers 400 "is not a metric the poll
  reads", shown in the form (correct).
- The **Polling** column is in the interface tables, which need interface
  data: no demo host answers SNMP, hence the SQL samples. Its cells read a
  dash for an interface the host's newest poll did not read.
- The incident's title names one router, either one: the journey waits for
  "down at Journey WAN site" and opens it by its link.
