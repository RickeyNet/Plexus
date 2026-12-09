// Sub-tabs of the Monitoring tabs that group several views (Devices, Events,
// Availability & SLA), and the paths those views had as top-level tabs. Kept
// apart from the components so App.tsx and the tests can read them
// (component files may only export components).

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
export type EventView = 'syslog' | 'security';
export type AvailabilityView = 'availability' | 'sla';

/** Monitoring > Devices: `/monitoring` (or `/monitoring/devices`), `/monitoring/devices/<view>`. */
export const DEVICE_VIEWS: MonitoringSubTab<DeviceView>[] = [
  {
    key: 'devices',
    label: 'Devices',
    feature: 'monitoring',
    note: 'Each inventory host with its latest poll: reachability, CPU, memory, interfaces, VPN tunnels and routes.',
  },
  // Wireless and Certificates open with a description of their own.
  { key: 'wireless', label: 'Wireless', feature: 'monitoring' },
  { key: 'certificates', label: 'Certificates', feature: 'monitoring' },
];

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

/** Monitoring > Availability & SLA: `/monitoring/availability`, `/monitoring/availability/sla`. */
export const AVAILABILITY_VIEWS: MonitoringSubTab<AvailabilityView>[] = [
  {
    key: 'availability',
    label: 'Availability',
    feature: 'monitoring',
    note: 'When each inventory host and each integration or cloud entity was up or down, from the polls and the source collections, with the vendor alert feeds below.',
  },
  {
    key: 'sla',
    label: 'SLA',
    feature: 'monitoring',
    note: 'How the measured uptime, latency, jitter and packet loss of the polled hosts compare with the SLA targets set under Configure > SLA Targets.',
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
