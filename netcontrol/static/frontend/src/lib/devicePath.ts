// The device page URL: `/devices/<hostId>` opens Overview and
// `/devices/<hostId>/<tab>` another tab. Every link to a device page is built
// here (through `DeviceLink` where it renders a link); tools/check_rules.py
// (`device-link`) fails on a hand-built one elsewhere in src/.

/** The device page's route (App.tsx). */
export const DEVICE_ROUTE = '/devices/:hostId/:tab?';

/** The device page's tabs, in display order. Overview is the default. */
export const DEVICE_TABS = [
  { id: 'overview', label: 'Overview' },
  { id: 'interfaces', label: 'Interfaces' },
  { id: 'routes', label: 'Routes' },
  { id: 'flow', label: 'Flow' },
  { id: 'timeline', label: 'Timeline' },
  { id: 'compliance', label: 'Compliance' },
  { id: 'hardware', label: 'Hardware' },
] as const;

export type DeviceTab = (typeof DEVICE_TABS)[number]['id'];

export const DEVICE_TAB_IDS: readonly DeviceTab[] = DEVICE_TABS.map((t) => t.id);

export const DEFAULT_DEVICE_TAB: DeviceTab = 'overview';

/** The query parameters a device page tab reads. */
export interface DeviceTabQuery {
  /** Interfaces: the interface whose detail is open, by name. Flow: the interface the views are cut to. */
  if?: string;
  /** Flow: the interface the views are cut to, by the index the flow records carry (one with no name). */
  if_index?: string;
  /** Flow: the view shown (`FLOW_VIEWS`, Top Talkers when absent). */
  view?: string;
  /** Flow: the window shown (a `FLOW_RANGES` preset; the page's range when absent). */
  window?: string;
  /** Timeline: the kind of entry listed (`TIMELINE_KINDS`). */
  kind?: string;
  /** Overview: the metric whose chart is picked out (a `CAPACITY_METRICS` key). */
  metric?: string;
  /** Hardware: the certificate whose detail is open, by key (`scan:12`). */
  cert?: string;
}

/**
 * The tabs of the twelve-tab page (before MC-05) and where their content went:
 * a URL naming one lands on its new home, its own query and hash kept.
 */
export const MOVED_DEVICE_TABS: Readonly<Record<string, { tab: DeviceTab; query?: DeviceTabQuery; hash?: string }>> = {
  errors: { tab: 'interfaces', hash: '#errors-qos' },
  qos: { tab: 'interfaces', hash: '#errors-qos' },
  alerts: { tab: 'timeline', query: { kind: 'alert' } },
  syslog: { tab: 'timeline', query: { kind: 'syslog' } },
  changelog: { tab: 'timeline', query: { kind: 'change' } },
  certificates: { tab: 'hardware', hash: '#certificates' },
};

/** The base path of a device page, without a tab. */
export function deviceBasePath(hostId: number | string): string {
  return `/devices/${encodeURIComponent(String(hostId))}`;
}

/** The path of `hostId`'s device page, on `tab` (Overview when omitted), with the tab's `query`. */
export function devicePath(hostId: number | string, tab?: DeviceTab, query?: DeviceTabQuery): string {
  const base = deviceBasePath(hostId);
  const path = tab && tab !== DEFAULT_DEVICE_TAB ? `${base}/${tab}` : base;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) if (value) params.set(key, value);
  const qs = params.toString();
  return qs ? `${path}?${qs}` : path;
}

/**
 * Where a URL naming a moved tab (`/devices/<id>/<old>`, or the older
 * `?tab=<old>`) now lands, or null when it names no moved tab. The URL's own
 * query and hash are kept; the new home's query fills only what it lacks, its
 * hash is used only when the URL has none.
 */
export function movedDeviceTabTarget(
  hostId: number | string,
  pathname: string,
  search: string,
  hash: string,
): { pathname: string; search: string; hash: string } | null {
  const base = deviceBasePath(hostId);
  const params = new URLSearchParams(search);
  const segment = pathname.startsWith(`${base}/`) ? pathname.slice(base.length + 1).split('/')[0] : '';
  const legacy = params.get('tab') ?? '';
  const old = Object.hasOwn(MOVED_DEVICE_TABS, segment)
    ? segment
    : !segment && Object.hasOwn(MOVED_DEVICE_TABS, legacy)
      ? legacy
      : '';
  if (!old) return null;
  const moved = MOVED_DEVICE_TABS[old];
  if (old === legacy) params.delete('tab');
  for (const [key, value] of Object.entries(moved.query ?? {})) if (value && !params.has(key)) params.set(key, value);
  const qs = params.toString();
  return {
    pathname: devicePath(hostId, moved.tab),
    search: qs ? `?${qs}` : '',
    hash: hash || moved.hash || '',
  };
}

/**
 * The text of a link to a device: its name, else its address, else
 * "Device <id>" when the caller knows neither.
 */
export function deviceLabel(hostId: number | string, name?: string | null, address?: string | null): string {
  return name?.trim() || address?.trim() || `Device ${hostId}`;
}
