import { describe, expect, it } from 'vitest';

import type { HealthHistory } from '@/api/deviceDetail';

import { healthSegments, NO_HISTORY, NOT_TRACKED, windowLabel } from './healthLine';

const HOUR = 3600_000;
const END = Date.parse('2026-12-15T12:00:00Z');
const iso = (ms: number) => new Date(ms).toISOString();

function history(hours: number, over: Partial<HealthHistory> = {}): HealthHistory {
  return {
    host_id: 4,
    start: iso(END - hours * HOUR),
    end: iso(END),
    polled: true,
    tracked_until: iso(END),
    state_at_start: null,
    reason_at_start: null,
    changes: [],
    ...over,
  };
}

const change = (hoursAgo: number, from: string, to: string) => ({
  at: iso(END - hoursAgo * HOUR),
  old_state: from,
  new_state: to,
  reason: null,
});

describe('healthSegments', () => {
  it('draws a day: the carried-in state to its first change, then each state to the next', () => {
    const segments = healthSegments(
      history(24, {
        state_at_start: 'critical',
        changes: [change(18, 'critical', 'ok'), change(6, 'ok', 'down')],
      }),
    );
    expect(segments.map((s) => s.state)).toEqual(['critical', 'ok', 'down']);
    expect(segments.map((s) => s.fraction)).toEqual([0.25, 0.5, 0.25]);
    expect(segments[0].fromMs).toBe(END - 24 * HOUR);
    expect(segments[2].toMs).toBe(END);
  });

  it('draws a week: a change two days old is inside it, and the state before it is carried in', () => {
    const changes = [change(30, 'ok', 'critical'), change(6, 'critical', 'ok')];
    const week = healthSegments(history(168, { state_at_start: 'ok', changes }));
    expect(week.map((s) => s.state)).toEqual(['ok', 'critical', 'ok']);
    expect(week[0].fromMs).toBe(END - 168 * HOUR);
    expect(week[1].fraction).toBeCloseTo(24 / 168);
    expect(week.reduce((sum, s) => sum + s.fraction, 0)).toBeCloseTo(1);
    // The same changes in a day: only the second is inside, the critical state is carried in.
    const day = healthSegments(history(24, { state_at_start: 'critical', changes: changes.slice(1) }));
    expect(day.map((s) => s.state)).toEqual(['critical', 'ok']);
  });

  it('is No history before the first change when none is stored before the window', () => {
    const segments = healthSegments(history(24, { changes: [change(12, 'unknown', 'ok')] }));
    expect(segments.map((s) => s.state)).toEqual([NO_HISTORY, 'ok']);
    expect(segments[0].fraction).toBe(0.5);
  });

  it('draws an empty history as one No history bar over the window', () => {
    const segments = healthSegments(history(24));
    expect(segments).toHaveLength(1);
    expect(segments[0]).toMatchObject({ state: NO_HISTORY, fraction: 1 });
  });

  it('carries a state through a window with no change inside it', () => {
    const segments = healthSegments(history(24, { state_at_start: 'warning' }));
    expect(segments.map((s) => [s.state, s.fraction])).toEqual([['warning', 1]]);
  });

  it('does not draw the last state as holding after the device left polling', () => {
    const segments = healthSegments(
      history(24, { polled: false, tracked_until: iso(END - 6 * HOUR), state_at_start: 'ok', changes: [change(12, 'ok', 'critical')] }),
    );
    expect(segments.map((s) => s.state)).toEqual(['ok', 'critical', NOT_TRACKED]);
    expect(segments[2].fraction).toBe(0.25);
  });

  it('is all Not tracked when the device was last polled before the window or never', () => {
    for (const tracked_until of [iso(END - 48 * HOUR), null]) {
      const segments = healthSegments(history(24, { polled: false, tracked_until, state_at_start: 'ok' }));
      expect(segments.map((s) => s.state)).toEqual([NOT_TRACKED]);
    }
  });

  it('returns nothing for times that do not parse', () => {
    expect(healthSegments(history(24, { start: 'soon' }))).toEqual([]);
  });
});

describe('windowLabel', () => {
  it('names hours and whole days', () => {
    expect([windowLabel(1), windowLabel(6), windowLabel(24), windowLabel(168)]).toEqual([
      '1 hour',
      '6 hours',
      '24 hours',
      '7 days',
    ]);
  });
});
