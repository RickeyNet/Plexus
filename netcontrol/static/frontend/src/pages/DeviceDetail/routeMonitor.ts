import type { RouteChangeKind, RouteEntry, RouteWatch } from '@/api/routeMonitor';

/** The next hops of a route as one line ("-" for none). */
export function hopsText(entry: RouteEntry | null | undefined): string {
  return entry && entry.next_hops.length > 0 ? entry.next_hops.join(', ') : '-';
}

/** `[distance/metric]` as the CLI prints it, or "" when neither is known. */
export function distanceText(entry: RouteEntry | null | undefined): string {
  if (!entry || (entry.distance == null && entry.metric == null)) return '';
  return `[${entry.distance ?? '?'}/${entry.metric ?? '?'}]`;
}

/** A VRF-qualified prefix: "192.0.2.0/24" or "192.0.2.0/24 (VRF BLUE)". */
export function prefixLabel(prefix: string, vrf: string): string {
  return vrf ? `${prefix} (VRF ${vrf})` : prefix;
}

/** What changed in a route, in words: "next hop A → B; protocol OSPF → BGP". */
export function changeText(kind: RouteChangeKind, before: RouteEntry | null, after: RouteEntry | null): string {
  if (kind === 'added') return `added via ${hopsText(after)} (${after?.protocol || 'unknown'})`;
  if (kind === 'withdrawn') return `withdrawn (was via ${hopsText(before)}, ${before?.protocol || 'unknown'})`;
  const parts: string[] = [];
  if (hopsText(before) !== hopsText(after)) parts.push(`next hop ${hopsText(before)} → ${hopsText(after)}`);
  if ((before?.protocol ?? '') !== (after?.protocol ?? ''))
    parts.push(`protocol ${before?.protocol || '-'} → ${after?.protocol || '-'}`);
  if (distanceText(before) !== distanceText(after))
    parts.push(`distance/metric ${distanceText(before) || '-'} → ${distanceText(after) || '-'}`);
  return parts.join('; ') || 'changed';
}

export function changeBadge(kind: RouteChangeKind): { label: string; tone: string } {
  if (kind === 'added') return { label: 'Added', tone: 'badge-success' };
  if (kind === 'withdrawn') return { label: 'Withdrawn', tone: 'badge-danger' };
  return { label: 'Changed', tone: 'badge-warning' };
}

export const DIFF_WINDOWS = [
  { key: '1h', label: 'Last hour', ms: 3_600_000 },
  { key: '24h', label: 'Last 24 hours', ms: 86_400_000 },
  { key: '7d', label: 'Last 7 days', ms: 7 * 86_400_000 },
  { key: '30d', label: 'Last 30 days', ms: 30 * 86_400_000 },
] as const;
export type DiffWindow = (typeof DIFF_WINDOWS)[number]['key'];

/** The start of a diff window ending at `now`, as ISO 8601 UTC to the minute
 * (so the query key stays the same for a minute). */
export function windowStart(window: DiffWindow, now: number): string {
  const ms = DIFF_WINDOWS.find((w) => w.key === window)?.ms ?? DIFF_WINDOWS[1].ms;
  const start = new Date(Math.floor((now - ms) / 60_000) * 60_000);
  return start.toISOString().replace(/\.\d{3}Z$/, 'Z');
}

/** An empty row of the watch editor. */
export function blankWatch(): RouteWatch {
  return { prefix: '', vrf: '', expected_next_hop: '', note: '' };
}

/** The rows to save: trimmed, the empty ones left out. */
export function watchesToSave(rows: RouteWatch[]): Pick<RouteWatch, 'prefix' | 'vrf' | 'expected_next_hop' | 'note'>[] {
  return rows
    .map((r) => ({
      prefix: r.prefix.trim(),
      vrf: r.vrf.trim(),
      expected_next_hop: r.expected_next_hop.trim(),
      note: r.note.trim(),
    }))
    .filter((r) => r.prefix !== '');
}
