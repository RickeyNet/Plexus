// The device Flow tab's URL: the view (`?view=`), the window (`?window=`)
// and the interface the views are cut to (`?if=<name>` or `?if_index=<n>`),
// so an alert, an interface's detail or Capacity opens who is using an
// interface in one click, and Back returns to the same view.

import { FLOW_RANGES } from '@/api/networkTools';
import { devicePath } from '@/lib/devicePath';

export type FlowView = 'talkers' | 'applications' | 'conversations' | 'interfaces' | 'timeline';

export type FlowWindow = (typeof FLOW_RANGES)[number];

/** The Flow tab's views, in display order; Top Talkers is the default. */
export const FLOW_VIEWS: { key: FlowView; label: string }[] = [
  { key: 'talkers', label: 'Top Talkers' },
  { key: 'applications', label: 'Applications' },
  { key: 'conversations', label: 'Conversations' },
  { key: 'interfaces', label: 'Interfaces' },
  { key: 'timeline', label: 'Timeline' },
];

export const DEFAULT_FLOW_VIEW: FlowView = 'talkers';

/** The window choices of the Flow tab. */
export const FLOW_WINDOW_OPTIONS: { key: FlowWindow; label: string }[] = FLOW_RANGES.map((r) => ({
  key: r,
  label: r,
}));

export function parseFlowView(value: string | null): FlowView | null {
  return FLOW_VIEWS.some((v) => v.key === value) ? (value as FlowView) : null;
}

export function parseFlowWindow(value: string | null): FlowWindow | null {
  return (FLOW_RANGES as readonly string[]).includes(value ?? '') ? (value as FlowWindow) : null;
}

/** An interface name from the URL (at most 200 characters), or null. */
export function parseFlowIfName(value: string | null): string | null {
  const name = (value ?? '').trim();
  return name ? name.slice(0, 200) : null;
}

/** An interface index from the URL (a whole number), or null. */
export function parseFlowIfIndex(value: string | null): number | null {
  return value && /^\d{1,15}$/.test(value) ? Number(value) : null;
}

/** Flow traffic is kept per interface only in the raw records; a longer window is cut to them. */
export function flowWindowCut(askedHours: number, shownHours: number | undefined): boolean {
  return shownHours != null && shownHours < askedHours;
}

/**
 * The top talkers of one interface of `hostId` (by name, as the device's
 * interface table names it) on the device Flow tab, over `window` when
 * given (else the page's range).
 */
export function flowTalkersPath(hostId: number | string, ifName: string, window?: FlowWindow): string {
  return devicePath(hostId, 'flow', { if: ifName, window });
}
