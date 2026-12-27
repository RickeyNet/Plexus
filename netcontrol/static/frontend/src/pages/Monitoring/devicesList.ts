// The URL of Monitoring > Devices > Devices (`/monitoring`): its search,
// filters and page live in the query string, so a summary tile, a link from
// another page and Back from a device page all land on the same list.
import type { MonitoredBy, MonitoringMode, MonitoringSummary, PollDownFilter } from '@/api/monitoring';
import { countLabel } from '@/lib/formatCount';
import { MONITORED_BY_FILTERS, MONITORING_MODE_LABELS } from '@/lib/monitoringMode';

import { ALERTS_BASE } from './monitoringTabs';

import { downInterfacesLink } from './downInterfaces';

/** The path of the Devices list. */
export const DEVICES_LIST_PATH = '/monitoring';

/** Hostname or address search (sent to the server). */
export const DEVICES_SEARCH_PARAM = 'q';
/** What monitors the host (`MonitoredBy`). */
export const DEVICES_BY_PARAM = 'by';
/** `1`: only the hosts whose health state is not OK. */
export const DEVICES_PROBLEMS_PARAM = 'problems';
/** `if_down` or `vpn_down`: only the hosts with a down interface or VPN tunnel. */
export const DEVICES_DOWN_PARAM = 'down';
/** The first row of the page shown (a multiple of the page size). */
export const DEVICES_OFFSET_PARAM = 'offset';

export const DEVICES_SEARCH_MAX = 200;

/** The name of each `down` filter, for its chip. */
export const DOWN_FILTER_LABELS: Record<PollDownFilter, string> = {
  if_down: 'With an interface down',
  vpn_down: 'With a VPN tunnel down',
};

export function parseMonitoredBy(value: string | null): MonitoredBy | null {
  return MONITORED_BY_FILTERS.some((f) => f.value && f.value === value) ? (value as MonitoredBy) : null;
}

export function parseProblems(value: string | null): boolean | null {
  return value === '1' ? true : null;
}

export function parseDownFilter(value: string | null): PollDownFilter | null {
  return value === 'if_down' || value === 'vpn_down' ? value : null;
}

/** The Devices list with these filters (none: every device). */
export function devicesListLink(filter: { by?: MonitoredBy; problems?: boolean; down?: PollDownFilter } = {}): string {
  const params = new URLSearchParams();
  if (filter.by) params.set(DEVICES_BY_PARAM, filter.by);
  if (filter.problems) params.set(DEVICES_PROBLEMS_PARAM, '1');
  if (filter.down) params.set(DEVICES_DOWN_PARAM, filter.down);
  const qs = params.toString();
  return qs ? `${DEVICES_LIST_PATH}?${qs}` : DEVICES_LIST_PATH;
}

/** One tile of the summary strip: its number and, for a count, the list it opens. */
export interface SummaryTile {
  label: string;
  value: string | number;
  tone?: 'danger' | 'warning';
  /** The list filtered to the rows counted; absent for an average or a total of things with no list. */
  to?: string;
  /** Names the target of the link. */
  title?: string;
}

/**
 * The tile of the devices left out because their monitoring is Off, opening
 * exactly those; none when there is no such device.
 */
export function offDevicesTiles(s: MonitoringSummary | undefined): SummaryTile[] {
  if (!s?.off_hosts) return [];
  return [
    {
      label: 'Not monitored',
      value: s.off_hosts,
      to: devicesListLink({ by: 'off' }),
      title: 'Show the devices with monitoring Off',
    },
  ];
}

/**
 * The summary strip of the Devices tab. Devices, IF Down, VPN Down and Open
 * Alerts are counts and open the rows they count; the averages and the up and
 * route totals (counts of interfaces, tunnels and routes, which have no list
 * here) stay text.
 */
export function summaryTiles(s: MonitoringSummary | undefined): SummaryTile[] {
  const ifDown = s?.interfaces_down ?? 0;
  const vpnDown = s?.vpn_tunnels_down ?? 0;
  const alerts = s?.open_alerts ?? 0;
  return [
    { label: 'Devices', value: s?.monitored_hosts ?? '-', to: devicesListLink(), title: 'Show every device' },
    ...offDevicesTiles(s),
    { label: 'Avg CPU', value: s?.avg_cpu != null ? `${s.avg_cpu}%` : '-', tone: s?.avg_cpu != null && s.avg_cpu >= 80 ? 'danger' : undefined },
    { label: 'Avg Mem', value: s?.avg_memory != null ? `${s.avg_memory}%` : '-', tone: s?.avg_memory != null && s.avg_memory >= 80 ? 'danger' : undefined },
    { label: 'IF Up', value: s?.interfaces_up ?? '-' },
    {
      label: 'IF Down',
      value: s?.interfaces_down ?? '-',
      tone: ifDown > 0 ? 'warning' : undefined,
      to: downInterfacesLink(),
      title: 'Show the down interfaces',
    },
    { label: 'VPN Up', value: s?.vpn_tunnels_up ?? '-' },
    {
      label: 'VPN Down',
      value: s?.vpn_tunnels_down ?? '-',
      tone: vpnDown > 0 ? 'warning' : undefined,
      to: devicesListLink({ down: 'vpn_down' }),
      title: 'Show the devices with a VPN tunnel down',
    },
    { label: 'Routes', value: s?.total_routes ?? '-' },
    {
      label: 'Open Alerts',
      value: s?.open_alerts ?? '-',
      tone: alerts > 0 ? 'danger' : undefined,
      to: ALERTS_BASE,
      title: 'Show the open alerts',
    },
  ];
}

const devicesText = (n: number) => countLabel(n, 'device', 'devices');
const skippedText = (n: number) =>
  `${countLabel(n, 'selected device', 'selected devices')} you may not change ${n === 1 ? 'is' : 'are'} left as ${n === 1 ? 'it is' : 'they are'}.`;

/** The confirmation of a monitoring mode set on many devices (`mode` null: inherit). */
export function monitoringModeConfirm(count: number, skipped: number, mode: MonitoringMode | null): string {
  const what =
    mode === null
      ? `Return ${devicesText(count)} to the monitoring mode of their group?`
      : `Set monitoring of ${devicesText(count)} to ${MONITORING_MODE_LABELS[mode]}?`;
  const off =
    mode === 'off'
      ? 'Off devices are never polled or reported down and are not counted in availability. Their open poll alerts are closed without a recovery notice.'
      : mode === null
        ? 'A device whose group is Off is no longer polled, and its open poll alerts are closed without a recovery notice.'
        : '';
  return [what, off, skipped ? skippedText(skipped) : ''].filter(Boolean).join(' ');
}

/** What the change did. */
export function monitoringModeResult(updated: number, skipped: number, alertsClosed: number): string {
  return [
    `Monitoring was set on ${devicesText(updated)}.`,
    alertsClosed ? `${countLabel(alertsClosed, 'open alert was', 'open alerts were')} closed.` : '',
    skipped ? skippedText(skipped) : '',
  ]
    .filter(Boolean)
    .join(' ');
}

/** What a bulk change set, in words. */
export function monitoringModeChangeLabel(mode: MonitoringMode | null): string {
  return mode === null ? 'Inherit from group' : MONITORING_MODE_LABELS[mode];
}

function changedSinceText(count: number): string {
  return `${countLabel(count, 'device was', 'devices were')} changed again since and ${count === 1 ? 'is' : 'are'} left as ${count === 1 ? 'it is' : 'they are'}.`;
}

/** The question before a bulk change is undone. */
export function monitoringUndoConfirm(devices: number, skipped: number, changedSince: number): string {
  return [
    `Return ${devicesText(devices)} to the monitoring mode ${devices === 1 ? 'it' : 'each'} had before this change? A device that returns to Off has its open poll alerts closed without a recovery notice.`,
    changedSince ? changedSinceText(changedSince) : '',
    skipped ? skippedText(skipped) : '',
  ]
    .filter(Boolean)
    .join(' ');
}

/** What the undo did. */
export function monitoringUndoResult(restored: number, skipped: number, changedSince: number): string {
  return [
    `${countLabel(restored, 'device has', 'devices have')} the monitoring mode from before the change.`,
    changedSince ? changedSinceText(changedSince) : '',
    skipped ? skippedText(skipped) : '',
  ]
    .filter(Boolean)
    .join(' ');
}
