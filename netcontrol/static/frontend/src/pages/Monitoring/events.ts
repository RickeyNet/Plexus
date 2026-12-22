// Pure helpers of Monitoring -> Events, kept apart from the component so they
// can be unit tested.

import type { EventAlert, EventVolume, SyslogEvent, SyslogEventsFilter } from '@/api/monitoring';
import { isActivationKey } from '@/lib/clickable';
import { localInputToIso } from '@/lib/datetime';
import type { TimeSeries } from '@/lib/echart';

/**
 * The key handler of a link inside an event row or detail: it keeps Enter
 * and Space, which would open the row too, off the row, and lets every
 * other key through. Stopping them all kept Escape from the detail dialog
 * while its sender link had focus (seen in MC-19).
 */
export function stopActivationKey(e: { key: string; stopPropagation: () => void }): void {
  if (isActivationKey(e.key)) e.stopPropagation();
}

/**
 * The Type filter. The values are the stored `event_type` of
 * trap_syslog_events (`syslog`, `trap`), which GET /metrics/events filters on.
 */
export const EVENT_TYPES: { value: string; label: string }[] = [
  { value: 'syslog', label: 'Syslog' },
  { value: 'trap', label: 'SNMP Trap' },
];

/** The host column: the inventory hostname, else the host id, else the source address. */
export function eventHostLabel(e: Pick<SyslogEvent, 'hostname' | 'host_id' | 'source_ip'>): string {
  if (e.hostname) return e.hostname;
  if (e.host_id != null) return String(e.host_id);
  return e.source_ip || '-';
}

/**
 * The React key of an event row: the stored row id, so a row keeps its key
 * when a refetch or the search shifts the list. The position is only the
 * fallback for a row without one.
 */
export function eventRowKey(e: SyslogEvent, index: number): string {
  return typeof e.id === 'number' ? `id:${e.id}` : `at:${index}`;
}

/**
 * The trap name of a stored trap message (`linkDown: ifIndex 12, ...` ->
 * `linkDown`); '' for an unknown trap (`SNMP trap <oid>: ...`) or a message
 * with no name.
 */
export function trapName(message: string | undefined): string {
  const text = message ?? '';
  const colon = text.indexOf(':');
  if (colon <= 0) return '';
  const head = text.slice(0, colon);
  return /^[A-Za-z][A-Za-z0-9]*$/.test(head) ? head : '';
}

// ── The URL of Monitoring > Events > Syslog & traps ──────────────────────────
// Filters and the open event live in the query string (monitoring-ux rule 7),
// so Back from a device or alert page returns to the same list.

/** The path of the Syslog & traps list. */
export const EVENTS_PATH = '/monitoring/events';
/** The event whose detail is open (its stored id). */
export const EVENT_PARAM = 'event';
export const EVENT_SEVERITY_PARAM = 'severity';
/** `trap`; absent: syslog. */
export const EVENT_TYPE_PARAM = 'type';
export const EVENT_SEARCH_PARAM = 'q';

/** The Severity filter (the stored syslog severities). */
export const EVENT_SEVERITIES: { value: string; label: string }[] = [
  { value: '', label: 'All severities' },
  { value: 'emergency', label: 'Emergency' },
  { value: 'alert', label: 'Alert' },
  { value: 'critical', label: 'Critical' },
  { value: 'error', label: 'Error' },
  { value: 'warning', label: 'Warning' },
  { value: 'notice', label: 'Notice' },
  { value: 'info', label: 'Info' },
  { value: 'debug', label: 'Debug' },
];

/** A stored id from the URL: a whole number above 0, else null. */
export function parseEventId(value: string | null): number | null {
  if (!value || !/^\d{1,15}$/.test(value)) return null;
  const n = Number(value);
  return n > 0 ? n : null;
}

export function parseEventType(value: string | null): string | null {
  return EVENT_TYPES.some((t) => t.value === value) ? value : null;
}

export function parseEventSeverity(value: string | null): string | null {
  return value && EVENT_SEVERITIES.some((s) => s.value === value) ? value : null;
}

/** The list of one type, searched (a sender's messages: `{ q: '192.0.2.1' }`). */
export function eventsLink(filter: { type?: string; q?: string } = {}): string {
  const params = new URLSearchParams();
  if (filter.type && filter.type !== 'syslog') params.set(EVENT_TYPE_PARAM, filter.type);
  if (filter.q) params.set(EVENT_SEARCH_PARAM, filter.q);
  const qs = params.toString();
  return qs ? `${EVENTS_PATH}?${qs}` : EVENTS_PATH;
}

// ── Time range ───────────────────────────────────────────────────────────────

/** The time range (`1h`, `24h`, `7d`, `30d`, `custom`); absent: every kept event. */
export const EVENT_RANGE_PARAM = 'range';
/** A custom range's start and end, as typed (`YYYY-MM-DDTHH:MM`, local time). */
export const EVENT_SINCE_PARAM = 'since';
export const EVENT_UNTIL_PARAM = 'until';
/** The page offset of the list. */
export const EVENT_OFFSET_PARAM = 'offset';

export const EVENT_RANGES: { value: string; label: string; hours?: number }[] = [
  { value: '', label: 'All kept' },
  { value: '1h', label: 'Last hour', hours: 1 },
  { value: '24h', label: 'Last 24 hours', hours: 24 },
  { value: '7d', label: 'Last 7 days', hours: 168 },
  { value: '30d', label: 'Last 30 days', hours: 720 },
  { value: 'custom', label: 'Custom' },
];

export function parseEventRange(value: string | null): string | null {
  return value && EVENT_RANGES.some((r) => r.value === value) ? value : null;
}

/** A custom range end from the URL (`YYYY-MM-DDTHH:MM`), else null. */
export function parseEventLocalTime(value: string | null): string | null {
  return value && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value) ? value : null;
}

/** The request filter of a range: the last N hours, a custom window (UTC), or none. */
export function eventRangeFilter(
  range: string | null,
  since: string | null,
  until: string | null,
): Pick<SyslogEventsFilter, 'lastHours' | 'since' | 'until'> {
  const preset = EVENT_RANGES.find((r) => r.value === range);
  if (preset?.hours) return { lastHours: preset.hours };
  if (range !== 'custom') return {};
  return {
    ...(since ? { since: localInputToIso(since) } : {}),
    ...(until ? { until: localInputToIso(until) } : {}),
  };
}

// ── Saved searches ───────────────────────────────────────────────────────────

/** The URL parameters a saved search keeps and restores. */
export const SAVED_SEARCH_PARAMS = [
  EVENT_TYPE_PARAM,
  EVENT_SEVERITY_PARAM,
  EVENT_SEARCH_PARAM,
  EVENT_RANGE_PARAM,
  EVENT_SINCE_PARAM,
  EVENT_UNTIL_PARAM,
] as const;

/** The filters of the current URL to save (empty ones left out). */
export function savedSearchFilters(params: URLSearchParams): Record<string, string> {
  const filters: Record<string, string> = {};
  for (const name of SAVED_SEARCH_PARAMS) {
    const value = params.get(name)?.trim();
    if (value) filters[name] = value;
  }
  return filters;
}

/** The URL changes that apply a saved search: its filters, every other filter cleared, the first page. */
export function applySavedSearchChanges(filters: Record<string, string>): Record<string, string | null> {
  const changes: Record<string, string | null> = { [EVENT_OFFSET_PARAM]: null, [EVENT_PARAM]: null };
  for (const name of SAVED_SEARCH_PARAMS) changes[name] = filters[name] ?? null;
  return changes;
}

/** The saved search whose filters are the current ones, else undefined. */
export function matchingSavedSearch<T extends { filters: Record<string, string> }>(
  searches: readonly T[],
  current: Record<string, string>,
): T | undefined {
  const key = (f: Record<string, string>) =>
    JSON.stringify(SAVED_SEARCH_PARAMS.map((name) => f[name] ?? ''));
  const want = key(current);
  return searches.find((s) => key(s.filters) === want);
}

// ── Volume chart ─────────────────────────────────────────────────────────────

/** The volume chart's series: syslog severities folded into four, by urgency. */
export const VOLUME_GROUPS: { name: string; severities: string[]; color: string }[] = [
  { name: 'Critical and above', severities: ['emergency', 'alert', 'critical'], color: 'var(--danger)' },
  { name: 'Error', severities: ['error'], color: 'var(--warning)' },
  { name: 'Warning', severities: ['warning'], color: 'var(--info)' },
  { name: 'Notice and below', severities: ['notice', 'info', 'debug'], color: 'var(--text-muted)' },
];

function volumeGroupIndex(severity: string): number {
  const i = VOLUME_GROUPS.findIndex((g) => g.severities.includes(severity));
  return i < 0 ? VOLUME_GROUPS.length - 1 : i;
}

// The most buckets the chart fills with zeros (a year of days, a month of hours).
const MAX_VOLUME_POINTS = 800;

/** Bucket start text (`YYYY-MM-DD HH:MM:SS`, UTC) of a time. */
function bucketText(ms: number): string {
  return new Date(ms).toISOString().slice(0, 19).replace('T', ' ');
}

/**
 * The volume chart's series, one per severity group, every bucket of the
 * window present (zero where nothing came in) so the lines do not jump
 * over quiet hours. Groups with no event are left out.
 */
export function volumeSeries(volume: EventVolume | undefined): TimeSeries[] {
  if (!volume) return [];
  const step = volume.bucket === 'day' ? 86_400_000 : 3_600_000;
  const parse = (text: string) => Date.parse(`${text.replace(' ', 'T')}Z`);
  const counts = new Map<string, number[]>();
  for (const b of volume.buckets) {
    const row = counts.get(b.start) ?? VOLUME_GROUPS.map(() => 0);
    row[volumeGroupIndex(b.severity)] += b.count;
    counts.set(b.start, row);
  }
  const starts: string[] = [];
  const from = parse(volume.since);
  const to = parse(volume.until);
  if (Number.isFinite(from) && Number.isFinite(to)) {
    for (let t = Math.floor(from / step) * step; t <= to && starts.length < MAX_VOLUME_POINTS; t += step) {
      starts.push(bucketText(t));
    }
  }
  for (const start of counts.keys()) if (!starts.includes(start)) starts.push(start);
  starts.sort();
  return VOLUME_GROUPS.map((g, i) => ({
    name: g.name,
    color: g.color,
    data: starts.map((time) => ({ time, value: counts.get(time)?.[i] ?? 0 })),
  })).filter((s) => s.data.some((p) => p.value > 0));
}

/** Events per volume group over the whole window: `[critical+, error, warning, other]`. */
export function volumeTotals(volume: EventVolume | undefined): number[] {
  const totals = VOLUME_GROUPS.map(() => 0);
  for (const b of volume?.buckets ?? []) totals[volumeGroupIndex(b.severity)] += b.count;
  return totals;
}

/** A sender's name in the top senders chart: its hostname, else its address. */
export function volumeSenderLabel(s: EventVolume['senders'][number]): string {
  return s.hostname || s.source_ip || '-';
}

/** Whether the sender of an event is an inventory host (`in_inventory`, else its `host_id`). */
export function senderInInventory(e: Pick<SyslogEvent, 'in_inventory' | 'host_id'>): boolean {
  return e.in_inventory ?? e.host_id != null;
}

/** The badge of a sender that is no inventory host, and why it matters. */
export const NOT_IN_INVENTORY = {
  text: 'Not in inventory',
  title: 'No inventory host has this address: no alert rule acts on its messages and it has no device page.',
};

/** The text of the link to the alert an event raised: names the alert and the rule. */
export function eventAlertText(alert: Pick<EventAlert, 'id' | 'rule_name'>): string {
  return `Alert #${alert.id}: ${alert.rule_name}`;
}

/** What a rule does with the event: `Raises`, `Clears`. */
export function matchActionText(action: string): string {
  if (action === 'raise') return 'Raises';
  if (action === 'clear') return 'Clears';
  return action || '-';
}
