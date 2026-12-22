import { TIME_RANGE_PRESETS, type CustomRange, type TimeRange, type TimeRangePreset } from './timeRange-context';

export const DEFAULT_TIME_RANGE: TimeRangePreset = '6h';
export const TIME_RANGE_STORAGE_KEY = 'plexus.timeRange';

const PRESET_HOURS: Record<TimeRangePreset, number> = {
  '1h': 1,
  '6h': 6,
  '24h': 24,
  '7d': 168,
  '30d': 720,
  '90d': 2160,
  '365d': 8760,
};

/**
 * The pages the time range applies to: they show `TimeRangeBar`, and only
 * there is `?range=` this range (other pages use the name for their own
 * filters).
 */
export function hasTimeRange(pathname: string): boolean {
  return (
    pathname === '/' ||
    pathname.startsWith('/dashboards') ||
    pathname === '/metric-compare' ||
    pathname.startsWith('/devices/') ||
    pathname === '/network-tools/traffic' ||
    pathname.startsWith('/network-tools/traffic/')
  );
}

/** The device tabs whose line charts can draw the period before: Overview and Interfaces. */
export function comparesOn(pathname: string): boolean {
  return /^\/devices\/[^/]+(\/(overview|interfaces))?\/?$/.test(pathname);
}

/** The presets the health history holds (`hours=` up to 720). */
export const HEALTH_RANGES = ['1h', '6h', '24h', '7d', '30d'] as const;

const HOUR_MS = 3_600_000;
const CUSTOM_RE = /^(\d{4})-(\d{2})-(\d{2})\.\.(\d{4})-(\d{2})-(\d{2})$/;

/** Local midnight of a day that exists (no 30 February), else null. */
function localDay(year: number, month: number, day: number): Date | null {
  const d = new Date(year, month - 1, day);
  const real = d.getFullYear() === year && d.getMonth() === month - 1 && d.getDate() === day;
  return real && year >= 2000 ? d : null;
}

/**
 * The instants custom dates cover: from the start of the first day to the end
 * of the last, never past `now`. Null for anything that is not two real days
 * in order, the first not in the future.
 */
export function customBounds(range: string, now = new Date()): { start: Date; end: Date } | null {
  const m = CUSTOM_RE.exec(range);
  if (!m) return null;
  const [y1, m1, d1, y2, m2, d2] = m.slice(1).map(Number);
  const start = localDay(y1, m1, d1);
  const last = localDay(y2, m2, d2);
  if (!start || !last || last < start || start >= now) return null;
  const end = new Date(y2, m2 - 1, d2 + 1);
  return { start, end: end > now ? now : end };
}

export function isCustomRange(value: string): value is CustomRange {
  return customBounds(value) != null;
}

/** A preset or valid custom dates, else null. */
export function parseTimeRange(raw: string | null): TimeRange | null {
  if (raw == null) return null;
  if (isTimeRangePreset(raw)) return raw;
  return isCustomRange(raw) ? raw : null;
}

/** The query parameters of a chart endpoint: `range`, or `start` and `end`. */
export function rangeQuery(range: string): Record<string, string> {
  const bounds = customBounds(range);
  if (!bounds) return { range };
  return { start: bounds.start.toISOString(), end: bounds.end.toISOString() };
}

/**
 * The period before a range: as long as the range and ending where it starts.
 * `shiftMs` moves its samples onto the range's time axis; `query` asks a
 * chart endpoint for it.
 */
export function previousWindow(range: string, now = new Date()) {
  const shown = customBounds(range, now) ?? {
    start: new Date(now.getTime() - PRESET_HOURS[isTimeRangePreset(range) ? range : DEFAULT_TIME_RANGE] * HOUR_MS),
    end: now,
  };
  const shiftMs = shown.end.getTime() - shown.start.getTime();
  const start = new Date(shown.start.getTime() - shiftMs);
  const end = shown.start;
  return { start, end, shiftMs, query: { start: start.toISOString(), end: end.toISOString() } };
}

export function isTimeRangePreset(value: unknown): value is TimeRangePreset {
  return typeof value === 'string' && (TIME_RANGE_PRESETS as readonly string[]).includes(value);
}

export function toHours(preset: TimeRangePreset): number {
  return PRESET_HOURS[preset];
}

/** Whole days covering the preset, never less than 1 (for `days=` endpoints). */
export function toDays(preset: TimeRangePreset): number {
  return Math.max(1, Math.ceil(PRESET_HOURS[preset] / 24));
}

/**
 * Largest allowed preset that does not exceed `range`; the smallest allowed
 * one when every allowed preset is longer. For endpoints that reject or
 * silently ignore the longer windows. Those endpoints end now, so custom dates
 * give the shortest preset reaching back to their start, else the longest.
 */
export function clampPreset<T extends TimeRangePreset>(range: TimeRange, allowed: readonly T[]): T {
  if (allowed.length === 0) throw new Error('clampPreset: allowed must not be empty');
  const sorted = [...allowed].sort((a, b) => PRESET_HOURS[a] - PRESET_HOURS[b]);
  if (!isTimeRangePreset(range)) {
    const bounds = customBounds(range);
    const hours = bounds ? (Date.now() - bounds.start.getTime()) / HOUR_MS : 0;
    return sorted.find((p) => PRESET_HOURS[p] >= hours) ?? sorted[sorted.length - 1];
  }
  const preset = range;
  let best = sorted[0];
  for (const p of sorted) {
    if (PRESET_HOURS[p] <= PRESET_HOURS[preset]) best = p;
  }
  return best;
}

/** Only presets are remembered: custom dates live in the URL. */
export function parseStoredTimeRange(raw: string | null): TimeRangePreset {
  return isTimeRangePreset(raw) ? raw : DEFAULT_TIME_RANGE;
}

const PRESET_PHRASES: Record<TimeRangePreset, string> = {
  '1h': 'hour',
  '6h': '6 hours',
  '24h': '24 hours',
  '7d': '7 days',
  '30d': '30 days',
  '90d': '90 days',
  '365d': '365 days',
};

/** "the last 6 hours", for sentences about a range. */
export function describePreset(preset: TimeRangePreset): string {
  return `the last ${PRESET_PHRASES[preset]}`;
}

/** "the last 6 hours", or "2026-10-01 to 2026-10-31" for custom dates. */
export function describeRange(range: TimeRange): string {
  return isTimeRangePreset(range) ? describePreset(range) : range.replace('..', ' to ');
}

/**
 * The next longer preset among `allowed`, or null when `preset` is already
 * the longest: what an empty panel offers to widen to.
 */
export function widerPreset<T extends TimeRangePreset>(
  preset: TimeRange,
  allowed: readonly T[] = TIME_RANGE_PRESETS as unknown as readonly T[],
): T | null {
  if (!isTimeRangePreset(preset)) return null;
  const longer = allowed.filter((p) => PRESET_HOURS[p] > PRESET_HOURS[preset]);
  if (longer.length === 0) return null;
  return longer.reduce((a, b) => (PRESET_HOURS[a] <= PRESET_HOURS[b] ? a : b));
}
