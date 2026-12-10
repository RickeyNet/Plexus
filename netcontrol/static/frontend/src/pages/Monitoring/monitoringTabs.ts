// Sub-tabs of the Monitoring tabs that group several views (Devices, Alerts,
// Events, Availability & SLA), and the paths those views had before. Kept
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

export type DeviceView = 'devices' | 'wireless' | 'certificates';
export type AlertView = 'alerts' | 'vendor';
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
  // Wireless and Certificates open with a description of their own.
  { key: 'wireless', label: 'Wireless', feature: 'monitoring' },
  { key: 'certificates', label: 'Certificates', feature: 'monitoring' },
];

/** Where Monitoring > Alerts is: its first sub-tab here, the others at `<base>/<key>`. */
export const ALERTS_BASE = '/monitoring/alerts';

/** Monitoring > Alerts: `/monitoring/alerts`, `/monitoring/alerts/vendor`. */
export const ALERT_VIEWS: MonitoringSubTab<AlertView>[] = [
  {
    key: 'alerts',
    label: 'Alerts',
    feature: 'monitoring',
    note:
      'The alerts raised on inventory devices by the polls, the rules and the integrations. While something is ' +
      'down or degraded right now, a summary above the list counts it, whether or not it raised an alert.',
  },
  {
    key: 'vendor',
    label: 'Vendor alerts',
    feature: 'monitoring',
    note:
      'The alerts Meraki, Cato, AWS and Azure report themselves, and the findings of the Cato egress and shared ' +
      'host checks. The alerts on an inventory device also appear in the Alerts list (Source filter).',
  },
];

/**
 * The paths of the Alerts sub-tabs after the first, each declared as its own
 * route in App.tsx: a static path outranks the alert detail page
 * (`/monitoring/alerts/:alertId`), which would otherwise take
 * `/monitoring/alerts/vendor` for an alert id.
 */
export const ALERT_VIEW_PATHS: readonly string[] = ALERT_VIEWS.slice(1).map((v) => `${ALERTS_BASE}/${v.key}`);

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
      'from each collection of a Meraki, Cato, FMC, Panorama, Appgate or OPNsense source and each AWS, Azure or ' +
      'GCP discovery. Meraki, Cato, AWS and Azure states are also refreshed between collections by status reads ' +
      '(Settings > Monitoring).',
  },
  {
    key: 'sla',
    label: 'SLA',
    feature: 'monitoring',
    note: 'How the measured uptime, latency, jitter and packet loss of the polled devices compare with the SLA targets set under Configure > SLA Targets.',
  },
];

/**
 * The views that were top-level Monitoring tabs: their old path and where it
 * leads now. App.tsx redirects each, keeping the query string and hash.
 */
export const MOVED_MONITORING_PATHS: readonly { from: string; to: string }[] = [
  { from: '/monitoring/wireless', to: '/monitoring/devices/wireless' },
  { from: '/monitoring/certificates', to: '/monitoring/devices/certificates' },
  { from: '/monitoring/security', to: '/monitoring/events/security' },
  { from: '/monitoring/sla', to: '/monitoring/availability/sla' },
];
