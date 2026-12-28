# Monitoring UX: rules, target layout, surface map

Paths are under `netcontrol/static/frontend/src/`. See [shared UI](shared-ui.md),
[page conventions](overview.md) and [browser journeys](../../.claude/skills/verify-plexus/features/README.md).
Update changed surface rows and their **Decisions**.

## Rules

1. **One click to the device.** Wherever an inventory device is named (row,
   tile, legend, modal) its name links to its device page through
   `DeviceLink` (`components/DeviceLink.tsx`); a
   path where a string is needed comes from `devicePath` (`lib/devicePath.ts`).
2. **Say why.** A row listed because something is wrong carries one plain
   line: what was measured, against what, since when, what raised it. A
   status badge alone is not a reason. The server supplies the facts; one
   frontend module writes the line.
3. **The device page answers first.** It opens with the device's state and
   every open reason it is flagged, each a link to the alert, interface,
   certificate, SLA target, probe or service behind it; "Nothing open" when
   clean.
4. **Everything has a detail.** A monitored thing that is not an inventory
   device (access point, integration entity, probe, path test, service,
   certificate) opens one kind of detail view with the same parts: state,
   why, history, related alerts, the inventory device it belongs to. The view
   has a URL.
5. **Counts open what they count.** A number in a summary strip or tile links
   to the list filtered to those rows.
6. **Fewer tabs.** A tab that only shows more about a row of another tab
   becomes that row's detail. Views of one kind of thing differ by a filter,
   not a tab. No third tab row. An old URL redirects to where its content
   went, query and hash kept (`MOVED_MONITORING_PATHS`).
7. **Back works.** Filter, sort and page live in the URL, so Back from a
   detail returns to the same list.
8. **Keyboard and names.** A clickable row works from the keyboard
   (`lib/clickable.ts`) and a link's text names its target.
9. **Nothing lost, nothing opened up.** No function is removed without a new
   home. A new or changed route has the authorization of the routes it reads
   beside (the per-group host scope too). The vendor parity standard
   (`AGENTS.md`) holds for integration entities.

## Target layout

Decided 2026-12-11; a reason against a step: **Decisions**.

| Where | Today | Target |
|-------|-------|--------|
| Monitoring > Devices | Devices, Wireless (+ clients), Certificates | unchanged |
| Monitoring > Alerts | Alerts, Vendor alerts | one list by the Source filter; done (MC-08) |
| Monitoring > Events | Syslog & traps, Security (IDS) | unchanged |
| Monitoring > Availability & SLA | Devices, Integrations, SLA + table tabs | no third row; done (MC-11) |
| Monitoring > Services | Services, Probes, Path tests | unchanged |
| Monitoring > Capacity | one view | unchanged |
| Monitoring > Configure | 9 sub-tabs | 5 (MC-14) |
| Device page | 12 tabs | 7: Overview, Interfaces (errors and QoS per interface), Routes, Flow, Timeline (alerts, syslog, changes, up / down by kind), Compliance, Hardware (certificates with it); done (MC-05) |

Tab sources: `pages/Monitoring/Monitoring.tsx` (TABS),
`pages/Monitoring/monitoringTabs.ts`, `pages/Monitoring/configureTabs.ts`,
`pages/Monitoring/serviceMonitoring.ts`, DEVICE_TABS in `lib/devicePath.ts`.

## Surface map

Components that show device or entity names or states. "Click" is what a
row opens. Excludes forms and pickers (names for selection only), OID profile
lists, dashboard lists and switcher, setup guide and Top Talkers (flow addresses).

### Monitoring (`pages/Monitoring/`)

| URL | File | Row | Click | Reason today | Gap | MC |
|-----|------|-----|-------|--------------|-----|----|
| /monitoring | DevicesTab.tsx, devicesList.ts | device card, strip tiles | card, name: device page; alert count: Alerts `?host=`; count tiles: filtered list or Alerts | state badge, top reason line, `?problems=1` | - | - |
| /monitoring/devices/interfaces | DownInterfacesTab.tsx | down interface | device name: device page | kind, down since | - | - |
| /monitoring/devices/wireless | WirelessTab.tsx, AccessPointTable.tsx, AccessPointHistoryModal.tsx, WirelessClientsTab.tsx | controller, access point | controller: filter; name: device; AP: `?ap=<id>` | state badge, `apReasons` | - | - |
| /monitoring/devices/certificates | CertificatesTab.tsx, CertificateTable.tsx, CertificateDetailModal.tsx | certificate | device name: device page; row: detail `?cert=<key>` | days-left badge, `certificateReasons` | - | - |
| /monitoring/alerts | AlertsTab.tsx | alert | subject (and its probe, `alertCheckLink`), metric, rule; page: Top talkers | badges, reason line | - | - |
| /monitoring/alerts/<id> | AlertDetail.tsx, AlertCommands.tsx | command run | View Output: dialog | reason line, run note | - | - |
| /monitoring/alerts/<id> | RouteSnapshotsModal.tsx | route snapshots | device name: device Overview; View: route table dialog | - | - | - |
| /monitoring/incidents/<id> | IncidentDetail.tsx, IncidentsPanel.tsx | incident, alert | title, device, metric | reason line | - | - |
| /monitoring/alerts?source= | AlertSourceEntriesPanel.tsx, AlertFeedPanel.tsx, CatoCheckPanel.tsx | feed entry, finding | device; entry, resource: `?entity=` | how alerted | - | - |
| /monitoring/configure?kind=feed | AlertFeedsTab.tsx | feed, check | Poll, Run | status | - | - |
| /monitoring/configure?kind=grouping | GroupingTestResults.tsx | alert a tested rule would group, by incident | device name: device page | severity badge, rule or metric, message | - | - |
| /monitoring/events | EventsTab.tsx, EventDetailModal.tsx, EventParts.tsx | event | sender, alert; row: `?event=` | severity, rule | - | - |
| /monitoring/configure?kind=syslog | SyslogActivitySection.tsx | sender, tag | Events `?q=` | rule badge | - | - |
| /monitoring/events/security | SecurityTab.tsx, SecurityEventDetailModal.tsx | IDS event | device, alert; row: `?event=` | action, rule | - | - |
| /monitoring/availability | AvailabilityTab.tsx, AvailabilityHostDetail.tsx | host state, outage | name: device page; row: `?host=<id>` | state badge | - | - |
| /monitoring/availability/integrations | TopologyAvailabilityPanel.tsx, TopologyEntitiesView.tsx, TopologyEntitiesTable.tsx, TopologyOutagesTable.tsx, TopologyEntityDetail.tsx, SourceReadTimes.tsx | entity, outage, source | row, name: `?entity=<key>` | `topologyEntityReasons` | - | - |
| /monitoring/availability/sla | SlaTab.tsx | host SLA | name: device page; row: `?host=<id>` | `slaMissLine` | - | - |

### Dashboard (`pages/Dashboard/`)

| URL | File | Row | Click | Reason today | Gap | MC |
|-----|------|-----|-------|--------------|-----|----|
| / | IntegrationsSection.tsx, StatRings.tsx, OverviewPanels.tsx, GroupHealthPanel.tsx, ChecksPanel.tsx | source card, count | filtered list | health badge | - (rule 5 holds) | - |
| / | DataFreshness.tsx | data age | Refresh | stale badge | - | - |

### Device page (`pages/DeviceDetail/`, `/devices/<id>`)

| Tab | File | Row | Click | Reason today | Gap | MC |
|-----|------|-----|-------|--------------|-----|----|
| above tabs | DeviceDetail.tsx, DeviceInfoBar.tsx, DeviceHealthHeader.tsx | the device, each open reason | tab: `/devices/<id>/<tab>`; Back; a reason: its alert, interface, certificate, SLA, probe or service (`reasonLink`); alert count: Alerts `?host=` | health header: state badge, reason lines (`lib/healthReason.ts`), What to check, suppression / maintenance, "Nothing open"; trace links | - | - |
| above tabs | HostDependencies.tsx | parent device | device page (`DeviceLink`) | - | - | - |
| above tabs | UpsStatusCard.tsx, SynologyStatusCard.tsx | vendor state | nothing | state badges; a fault is a `vendor` reason in the header | - | - |
| Interfaces | InterfaceTab.tsx, InterfaceDetail.tsx, ErrorTrendingTab.tsx (ErrorsQosSummary, InterfaceErrors), QosTab.tsx (InterfaceQos), IpsecPeersSection.tsx, BgpIntentSection.tsx | interface, error event, QoS class, peer, intent | interface name (tables, Errors, QoS, error events): row detail `?if=<name>`; class: history; Top talkers: Flow `?if=` | status badges; error counts, "N dropping", error event severity, root cause | - | - |
| Routes | RoutesTab.tsx | route, change | nothing | change badges | - | - |
| Timeline | TimelineTab.tsx (merge: timeline.ts), AlertCorrelationModal.tsx | alert, syslog message, change, up / down change | alert: its alert page, Correlate: modal; interface up / down: its row detail; Kind filter `?kind=` | severity or state badge, alert metric and state, changed fields and user | - | - |
| Hardware | HardwareTab.tsx, DeviceCertificates.tsx (`#certificates`) | component, certificate | certificate, its reason: `?cert=<key>` | state badges, certificate reason line | - | - |
| Overview | DeviceDetail.tsx, PollHistory.tsx (`#poll-history`) | poll, chart | nothing; `?metric=`: see MC-13 | status (error text in the title) | - | - |

### Topology, Inventory and Floor Plans

| URL | File | Row | Click | Reason today | Gap | MC |
|-----|------|-----|-------|--------------|-----|----|
| /topology | NodeDetails.tsx, MerakiDetails.tsx | collected sections | entity view; Expand: dialog, Escape restores focus | vendor values | names no inventory device | - |
| /inventory | Inventory.tsx, HostPanel.tsx, AddressConfirmation.tsx | virtualized host row | name: device Overview (Monitoring access); row: side panel | address confirmation, panel health reason | - | - |
| /floor-plan/map | SiteMap.tsx, SiteFlaggedModal.tsx | site marker, device | `?site=<id>`; device and reason links with Monitoring access | scoped counts, `reasonLine` with Monitoring access | - | - |

## Decisions

- 2026-12-11 (MC-01): one map row per file, under its first URL.
- 2026-12-11 (MC-02): every device page link goes through `DeviceLink` or
  `devicePath(hostId, tab?)`; `tools/check_rules.py` rule `device-link` fails
  on a hand-built `/devices/${...}` anywhere in `src/` but
  `lib/devicePath.ts`. The route is `DEVICE_ROUTE`
  (`/devices/:hostId/:tab?`), the tabs `DEVICE_TABS` in `lib/devicePath.ts`
  (MC-05 changes the list there); `/devices/<id>` is Overview, an unknown or
  hidden tab is rewritten to it. A tab change replaces the history entry, so
  Back returns to the list it came from. A link's
  text is the device's name, else its address, else "Device <id>"
  (`deviceLabel`); the alert correlation rows now carry `hostname`.
  `DeviceLink` has no `onClick`: wrap it in an element that stops
  propagation inside a clickable row.
- 2026-12-11 (MC-03): the server answers "what state is this host in and
  why" in one module, `netcontrol/host_health.py` (doc:
  [Health reasons](../../docs/monitoring.md#health-reasons)). `GET /api/monitoring/hosts/{id}/health`
  returns `{host_id, state, reachability, reasons[], alerts_open,
  alerts_open_worst, alerts_acked, alerts_acked_worst, suppressed,
  suppressed_metrics, maintenance}`; `state` is `down`, `unreachable`,
  `critical`, `warning` or `ok`. Every reason has the same keys
  (`host_health.reason_fields`): `kind` (`host_down`, `host_unreachable`,
  `vendor`, `interface_down`, `alert`, `sla_missed`, `certificate`, `probe`,
  `service`), `severity`, `since`, `message`, `subject` (`{type, id, name}`
  or null; type `interface`, `sla_target`, `certificate`, `probe`,
  `service`, `vendor`), `alert_id`, `alert_type`, `metric`, `value`,
  `threshold`, `rule_id`, `rule_name`, `acknowledged`, plus kind facts
  (`behind`, `status`, `tier`, `days_left`, `members`, `vendor`), worst
  first. The rows of `GET /api/monitoring/polls` and
  the Dashboard's `device_health` carry `health: {state, top_reason,
  reason_count, alerts_open, alerts_acked, suppressed, maintenance}`;
  each alert of
  `GET /api/monitoring/alerts` carries `reason` (the same shape) and
  `rule_name`. The frontend module that writes the line from these facts
  is MC-04's.
- 2026-12-11 (MC-04): one module writes every reason line and picks its
  link: `lib/healthReason.ts` (`reasonLine(reason, {sources, now})`:
  message · measured against what · since when · raised by what ·
  acknowledged; `reasonLink(reason, hostId)`; `healthState`,
  `healthWindows`; `alertDetailLink`, re-exported by
  `pages/Monitoring/helpers.ts`). `alertOriginKind` sorts an alert by what
  raised it; `pages/Monitoring/alertOrigin.ts` writes its long sentence from
  that sorting. Pass `ALERT_SOURCES` as `sources` so a vendor feed is named.
  The types are `HealthReason` and `HostHealth` (`api/monitoring.ts`), the
  hook `useHostHealth` (`api/deviceDetail.ts`). `reasonLink` opens a
  probe's or service's detail (MC-12).
  The device page header is `pages/DeviceDetail/DeviceHealthHeader.tsx`;
  a 403 or 404 says the health is not available, nothing else.
- 2026-12-11 (MC-05): seven device tabs (`DEVICE_TABS`). `devicePath(id,
  tab, {if, kind})`: `?if=<name>` opens an interface's row detail
  (`InterfaceDetail.tsx`, above the tables), `?kind=` (`alert`, `syslog`,
  `change`, `state`) filters the Timeline. An old tab in a URL (path or
  `?tab=`) goes through `movedDeviceTabTarget` (`MOVED_DEVICE_TABS`) to its
  new home before render, query and hash kept. `reasonLink`: interface to
  `?if=`, certificate to `hardware#certificates` (the page does not scroll
  to a hash). Timeline: newest 50 alerts, 100 syslog, 50 changes, 100 up /
  down (`useHostTransitions`, `/api/availability/transitions?host_id=`),
  merged by `mergeTimeline`; Changes shows the paged change log; a 403 on
  changes hides only them. `ErrorTrendingTab.tsx` and `QosTab.tsx` keep
  their names but are interface parts. Where the twelve tabs' parts went:

  | Old tab: part | New place |
  |---------------|-----------|
  | Interface Errors: active events (Ack, Resolve) | Interfaces > Errors and QoS by interface; the detail |
  | Interface Errors: summary, trend charts, resolved events | Errors and QoS by interface (counts above 0); the detail (counts, chart, events) |
  | QoS: classes, last read, cap warning, history | the detail; policies and dropping classes in Errors and QoS by interface |
  | Alerts (50, Correlate), Syslog (100), Changelog (paged) | Timeline, Kind Alerts / Syslog / Changes; an alert opens its page |
  | Certificates (list, Check now) | Hardware > Certificates |
  | (new) up / down of host and interfaces | Timeline, Kind Up / down |
- 2026-12-11 (MC-06): a list keeps filters and page in the URL
  (Devices: `devicesList.ts`, page via `useFilterOffsetParam`). `GET
  /api/monitoring/polls`: `down` (`POLL_DOWN_SQL`), `problems=true` (live
  health not `ok`, scoped ids first, lean poll rows for the page only).
  Links inside a clickable card stop propagation. Strip counts link;
  averages and up / route totals stay text. A row detail's URL is a parameter of the
  page listing it: `?ap=<id>`, `?cert=<key>` (`scan:<id>`, `manual:<id>`,
  `opnsense:...`); open pushes, Close drops it. A page whose filter can
  hide every row mounts `AccessPointDetailFromUrl` /
  `CertificateDetailFromUrl` itself (`detailOutside`). `apReasons`,
  `certificateReasons` write the why.
- 2026-12-12 (MC-07): 0191 lets `host_id` be NULL:
  `subject_kind` (`probe`, `path_test`, `saved_path`, `endpoint`, `vendor_alert`), `subject_ref`,
  `subject_name`. `deliver_alert(subject_kind=)` raises it; resolving
  sends a recovery. Unrestricted callers only.
- 2026-12-12 (MC-08): Source keys `ALERT_SOURCE_FILTERS` (`helpers.ts`)
  match `_alerts_where` (`ALERT_SOURCE_SUBJECTS`, `ALERT_SOURCE_TYPES`,
  `device`); `alertSourceEntries` picks the feed panel. `alertSubjectLink`
  opens a probe's or path test's detail (MC-12); `alertRuleLink` is `?rule=<id>`. Notices:
  `monitoring_alert_notifications`; page parts: `alertDetailParts.ts`;
  feed settings: Configure > Rules, Kind feed (MC-14).
- 2026-12-12 (MC-11): Availability & SLA keeps the period in `?days=`
  (`AVAILABILITY_DAYS_PARAM`, 1-365) and has no table tabs; an old `?view=`
  is ignored. Row details: Devices and SLA `?host=<id>`
  (`availabilityHostPath`, `slaHostPath` in `helpers.ts`), Integrations
  `?entity=<topologyEntityKey>` (`topologyEntityPath`, `withEntityParam`,
  `TopologyEntityDetailFromUrl`; MC-15 links there). `GET
  /api/availability/topology/entity` returns `{entity, sla, host, alerts}`
  summary entities carry `behind`. `topologyEntityReasons` writes an
  entity's why, `slaMiss.ts` a missed target's.
- 2026-12-12 (MC-12; its map rows dropped: ServiceListTab, ProbesTab,
  PathTestsTab and their details): details are list parameters
  (`lib/serviceMonitoringPaths.ts`): `?service=`, `?probe=`, `?path_test=`,
  opened by `useDetailParam`; a gone id says "not found". Services keep
  `?days=`. Why: `serviceCauses`, `probeReasonLine`, `pathTestReasonLine`
  (`lastAnsweringHop`).
- 2026-12-12 (MC-13; its map rows dropped: CapacityTab, DhcpPoolsPanel,
  QosTopDropsPanel): filters in the URL (`?metric=`, `?range=`, `?group=`,
  `?threshold=`, `none` = cleared; `?dhcp_q=`, `?dhcp_level=`). Why:
  `capacityReasonLine`, `dhcpPoolReason`, `qosDropReason`. An estimate
  opens `capacityChartPath` (Overview `?metric=`: CPU / memory outlined,
  others charted on top); a pool `?pool=<id>`; a QoS class `?if=`.
- 2026-12-12 (MC-15; its map rows dropped: the Dashboard panels,
  AlertsRightNow, NodeDetails, MonitoringSummary, HostDataTabs, EdgeDetails,
  HostPanel): a Needs attention / Right now `Issue` lists `IssueItem`s
  (`{text, to?, why?}`, `criticalIssues.ts`); `IssueList` links each item,
  the count and the action open `target`, and `issueReason` writes the row's
  line (the first item's why). A Dashboard device's why is `deviceWhy`
  (`pages/Dashboard/deviceReason.ts`): `reasonLine(health.top_reason)`, else
  the value against `USAGE_THRESHOLDS`; `DeviceHealth.health` is typed. An
  integration problem opens `topologyEntityPath(p)`. `GET /api/annotations`
  events carry `host_id`, `hostname` (`host_id=N`, exact; scoped: the asked host only).
  Custom panels list their hosts under a
  line, bar or heatmap chart (`panelHosts`). Overlay: `NodeMonitoringMark`
  has `detailHref` / `detailLabel` (host: `devicePath`, entity: its entity
  view, type `device`); the state mark opens it, the alert pill
  `alertsHref`. Inventory host panel: `useHostHealth`, badge to the device
  page, top reason via `reasonLink`.
- 2026-12-12 (MC-14; its map rows dropped: RulesTab, SuppressionsTab,
  SlaTargetsTab, SyslogRulesTab, TrapRulesSection): six sub-tabs
  (`CONFIGURE_TABS`): Rules (`ConfigureRulesTab.tsx`, `?kind=`
  `metric|syslog|trap|feed|grouping`; feeds are a Kind),
  Suppressions, SLA Targets, OID Profiles, Graphs (`GraphsTab.tsx`,
  sections; hash scroll waits for the lists through its target), Not
  monitored (`NotMonitoredTab.tsx`). Redirects
  may add a query or hash (`lib/redirectTarget.ts`). Counts: `GET
  /api/monitoring/alert-counts/by-rule` (`{by_rule, by_metric}`,
  unacknowledged, object scope; `RuleAlertCount`): an alert rule by id
  (Alerts `?rule=<id>`), a syslog or trap rule by metric (`?metric=`; no
  `rule_id`). One-device scope: `ScopeLabel`.
- 2026-12-12 (MC-17; its row dropped): the catalog
  `netcontrol/alert_guidance.py` gives alert detail and health reasons
  `guidance`, list rows `guidance_key` (`/api/monitoring/alert-guidance`);
  UI: `WhatToCheck`.
- MC-18 / MP-14: `pages/Monitoring/monitoringRules.test.tsx` checks rules
  1, 2, 5 and 8; device-naming Monitoring components must be in `SURFACES`
  or `NOT_RENDERED`. Also Inventory rows and the Meraki entity
  link; live journeys: scrolling, keys, dialog focus.
- 2026-12-12 (MC-19): a link in a clickable row stops only Enter and
  Space (`stopActivationKey`), never Escape.
- 2026-12-12 (MC-20): scoped callers: `behind` names their root causes
  (`scope_behind`), an event's `alert` their hosts'; notice `error`: admins.
- 2026-12-14 (MP-02): alerts of one thing: `subjectAlertsPath` (`helpers.ts`,
  `?subject_kind=&subject_ref=`, `about` the chip), resolved server-side by
  `_alert_subject_filter`
  (`netcontrol/routes/monitoring.py`; kinds and keys there).
  Feed rows and Cato findings carry `entity_key`; a certificate reason's
  subject `key`.
- 2026-12-14 (MP-01): Rules `?kind=baseline`; band: `lib/baselineBand.ts`.
- 2026-12-14 (MP-07): Flow `?view=&window=&if=` (`flowView.ts`).
- 2026-12-14 (MP-08): Capacity `?if_stat=&if_threshold=`; `interfaceCapacityReason`.
- 2026-12-15 (MP-09): alert page **Show commands** (`AlertCommands.tsx`,
  `jobs`): a new catalog entry needs its topics in
  `netcontrol/alert_commands.py`.
- 2026-12-15 (MP-53): Rules `?kind=state` (`RunningChecksTab.tsx`).
