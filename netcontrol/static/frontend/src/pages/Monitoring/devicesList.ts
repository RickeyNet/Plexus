// The URL of Monitoring > Devices > Devices (`/monitoring`): its search,
// filters and page live in the query string, so a summary tile, a link from
// another page and Back from a device page all land on the same list.
import type { MonitoredBy, MonitoringSummary, PollDownFilter } from '@/api/monitoring';
import { MONITORED_BY_FILTERS } from '@/lib/monitoringMode';

import { ALERTS_BASE } from './monitoringTabs';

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
export function devicesListLink(filter: { problems?: boolean; down?: PollDownFilter } = {}): string {
  const params = new URLSearchParams();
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
    { label: 'Avg CPU', value: s?.avg_cpu != null ? `${s.avg_cpu}%` : '-', tone: s?.avg_cpu != null && s.avg_cpu >= 80 ? 'danger' : undefined },
    { label: 'Avg Mem', value: s?.avg_memory != null ? `${s.avg_memory}%` : '-', tone: s?.avg_memory != null && s.avg_memory >= 80 ? 'danger' : undefined },
    { label: 'IF Up', value: s?.interfaces_up ?? '-' },
    {
      label: 'IF Down',
      value: s?.interfaces_down ?? '-',
      tone: ifDown > 0 ? 'warning' : undefined,
      to: devicesListLink({ down: 'if_down' }),
      title: 'Show the devices with an interface down',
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
