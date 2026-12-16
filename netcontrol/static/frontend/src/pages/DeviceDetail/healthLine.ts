/**
 * The health line of the device Overview: one bar over the chosen window
 * made from the stored health changes (`GET /api/monitoring/hosts/{id}/health-history`,
 * `netcontrol/health_history.py`). The window opens with the state carried in
 * from before its left edge; a window with no stored change before the first
 * one is "No history"; and a device that is no longer polled is drawn only as
 * far as its newest poll (a state does not hold while nothing records
 * changes), the rest is "Not tracked". Pure, unit tested in healthLine.test.ts.
 */
import type { HealthHistory } from '@/api/deviceDetail';
import type { HealthReason } from '@/api/monitoring';

/** Segment states that are not a host state. */
export const NO_HISTORY = 'no_history';
export const NOT_TRACKED = 'not_tracked';

export interface HealthSegment {
  /** A host state (`ok`, `warning`, `critical`, `unreachable`, `down`), `no_history` or `not_tracked`. */
  state: string;
  fromMs: number;
  toMs: number;
  /** Share of the window, 0 to 1. */
  fraction: number;
  /** The top reason the state began with; null for none. */
  reason: HealthReason | null;
}

/** The segments of a window, in time order, covering all of it. Empty when its times do not parse. */
export function healthSegments(history: HealthHistory): HealthSegment[] {
  const start = Date.parse(history.start);
  const end = Date.parse(history.end);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return [];
  const tracked = history.tracked_until ? Date.parse(history.tracked_until) : NaN;
  const limit = Number.isFinite(tracked) ? Math.min(Math.max(tracked, start), end) : start;
  const span = end - start;
  const segments: HealthSegment[] = [];
  const push = (state: string, from: number, to: number, reason: HealthReason | null) => {
    if (to <= from) return;
    const last = segments[segments.length - 1];
    if (last && last.state === state && last.reason === reason) {
      last.toMs = to;
      last.fraction = (to - last.fromMs) / span;
      return;
    }
    segments.push({ state, fromMs: from, toMs: to, fraction: (to - from) / span, reason });
  };

  let state = history.state_at_start ?? NO_HISTORY;
  let reason = history.reason_at_start;
  let from = start;
  for (const change of history.changes) {
    const at = Date.parse(change.at);
    if (!Number.isFinite(at)) continue;
    const when = Math.min(Math.max(at, start), limit);
    push(state, from, when, reason);
    state = change.new_state;
    reason = change.reason;
    from = Math.max(from, when);
  }
  push(state, from, limit, reason);
  push(NOT_TRACKED, limit, end, null);
  return segments;
}

/** The window's length as a phrase: "24 hours", "7 days". */
export function windowLabel(hours: number): string {
  if (hours >= 48 && hours % 24 === 0) return `${hours / 24} days`;
  return hours === 1 ? '1 hour' : `${hours} hours`;
}
