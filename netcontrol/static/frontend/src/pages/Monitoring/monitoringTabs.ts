// Sub-tabs of the Monitoring tabs that group several views (Devices, Alerts,
// Events, Availability & SLA; Alerts is one list), and the paths those views had before. Kept
// apart from the components so App.tsx and the tests can read them
// (component files may only export components). No imports: App.tsx loads
// this file with the app shell.

/** One sub-tab: its path segment, label, gate and what the view shows. */
export interface MonitoringSubTab<K extends string> {
  key: K;
  label: string;
  feature: string;
  /**
   * One muted line under the sub-tab bar saying what the view is and how it
   * differs from its neighbours. Left out when the view opens with its own.
   */
  note?: string;
}

export type DeviceView = 'devices' | 'interfaces' | 'wireless' | 'clients' | 'certificates';
export type EventView = 'syslog' | 'security';
export type AvailabilityView = 'devices' | 'integrations' | 'sla';

/** Monitoring > Devices: `/monitoring` (or `/monitoring/devices`), `/monitoring/devices/<view>`. */
export const DEVICE_VIEWS: MonitoringSubTab<DeviceView>[] = [
  {
    key: 'devices',
    label: 'Devices',
    feature: 'monitoring',
    note: 'Each inventory device with its latest poll: reachability, CPU, memory, interfaces, VPN tunnels and routes.',
  },
  {
    key: 'interfaces',
    label: 'Interfaces down',
    feature: 'monitoring',
    note: 'Every down interface of the polled devices, from their latest polls. Tick rows, or select all that match, to never monitor them, return them to the rules or mark them critical.',
  },
  // Wireless, Wireless clients and Certificates open with a description of their own.
  { key: 'wireless', label: 'Wireless', feature: 'monitoring' },
  { key: 'clients', label: 'Wireless clients', feature: 'monitoring' },
  { key: 'certificates', label: 'Certificates', feature: 'monitoring' },
];

/** Where Monitoring > Alerts is: one list, no sub-tabs (its Source filter picks the kind of alert). */
export const ALERTS_BASE = '/monitoring/alerts';

/** The muted line above the one Alerts list: what it holds and how to narrow it. */
export const ALERTS_NOTE =
  'Every alert in one list: raised on inventory devices by the polls, the rules, traps and syslog, on probes and ' +
  'path tests, and the alerts Meraki, Cato, AWS, Azure, Cisco ACI and Cisco Catalyst SD-WAN report, with the findings of the Cato checks. The Source ' +
  'filter keeps one kind; a vendor feed or check adds its own entries below the list. The feed settings are under ' +
  'Configure > Rules (Kind: Vendor alert feeds).';

/** Monitoring > Events: `/monitoring/events`, `/monitoring/events/security`. */
export const EVENT_VIEWS: MonitoringSubTab<EventView>[] = [
  {
    key: 'syslog',
    label: 'Syslog & traps',
    feature: 'monitoring',
    note: 'The syslog messages and SNMP traps devices sent, as received. Syslog and trap rules turn some of them into alerts, which are on the Alerts tab.',
  },
  // Security opens with a description of its own.
  { key: 'security', label: 'Security (IDS)', feature: 'monitoring' },
];

/** Where Monitoring > Availability & SLA is: its first sub-tab here, the others at `<base>/<key>`. */
export const AVAILABILITY_BASE = '/monitoring/availability';

/**
 * Monitoring > Availability & SLA: `/monitoring/availability` (devices),
 * `/monitoring/availability/integrations`, `/monitoring/availability/sla`.
 */
export const AVAILABILITY_VIEWS: MonitoringSubTab<AvailabilityView>[] = [
  {
    key: 'devices',
    label: 'Devices',
    feature: 'monitoring',
    note: 'When each inventory device and its interfaces were up or down, from the monitoring polls.',
  },
  {
    key: 'integrations',
    label: 'Integrations',
    feature: 'monitoring',
    note:
      'When the sites, devices, uplinks, tunnels and cloud connections the integrations report were up or down, ' +
      'from source collections and cloud discoveries. Cisco ACI collections update device and connection states ' +
      'and health scores. APIC faults appear separately under Alerts. For Cisco Catalyst SD-WAN, collections update availability ' +
      'and tunnel quality. Manager alarms arrive separately under Alerts. Meraki, Cato, AWS and Azure states ' +
      'are also refreshed between collections by status reads (Settings > Monitoring).',
  },
  {
    key: 'sla',
    label: 'SLA',
    feature: 'monitoring',
    note: 'How the measured uptime, latency, jitter and packet loss of the polled devices compare with the SLA targets set under Configure > SLA Targets.',
  },
];

/**
 * The views that were top-level Monitoring tabs or sub-tabs: their old path
 * and where it leads now. App.tsx redirects each (`PathRedirect`), keeping the
 * old link's query string and hash; a `to` with a query or hash of its own
 * merges them.
 */
export const MOVED_MONITORING_PATHS: readonly { from: string; to: string }[] = [
  { from: '/monitoring/wireless', to: '/monitoring/devices/wireless' },
  { from: '/monitoring/certificates', to: '/monitoring/devices/certificates' },
  { from: '/monitoring/security', to: '/monitoring/events/security' },
  { from: '/monitoring/sla', to: '/monitoring/availability/sla' },
  // The Vendor alerts sub-tab: its alerts are rows of the one list (Source filter).
  { from: '/monitoring/alerts/vendor', to: '/monitoring/alerts' },
  // Configure's nine sub-tabs folded to five (MC-14, configureTabs.ts): the
  // syslog and trap rules and the alert feeds are kinds of Rules (`?kind=`),
  // the three graph sub-tabs sections of Graphs (`#<section>`).
  { from: '/monitoring/configure/syslog-rules', to: '/monitoring/configure?kind=syslog' },
  { from: '/monitoring/configure/alert-feeds', to: '/monitoring/configure?kind=feed' },
  { from: '/monitoring/configure/graph-templates', to: '/monitoring/configure/graphs#graph-templates' },
  { from: '/monitoring/configure/host-templates', to: '/monitoring/configure/graphs#host-templates' },
  { from: '/monitoring/configure/graph-trees', to: '/monitoring/configure/graphs#graph-trees' },
];
