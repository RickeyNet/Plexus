// The Overview's health line: one bar of the stored states, the loading and
// not-readable notes. Rendered without a DOM; the history hook is mocked.
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import type { HealthHistory } from '@/api/deviceDetail';

import { HealthLineCard } from './HealthLineCard';

let answer: { data?: HealthHistory; isLoading: boolean; isError: boolean; error: unknown };
vi.mock('@/api/deviceDetail', () => ({ useHostHealthHistory: () => answer }));

const END = Date.parse('2026-12-15T12:00:00Z');
const iso = (hoursAgo: number) => new Date(END - hoursAgo * 3600_000).toISOString();

beforeEach(() => {
  answer = { isLoading: false, isError: false, error: null };
});

describe('HealthLineCard', () => {
  it('draws a segment per stored stretch with the carried-in state first', () => {
    answer.data = {
      host_id: 5,
      start: iso(24),
      end: iso(0),
      polled: true,
      tracked_until: iso(0),
      state_at_start: 'critical',
      reason_at_start: null,
      changes: [{ at: iso(6), old_state: 'critical', new_state: 'ok', reason: null }],
    };
    const html = renderToStaticMarkup(<HealthLineCard hostId={5} range="24h" />);
    expect(html).toContain('Health over the last 24 hours');
    expect(html).toContain('Critical 75%, OK 25%');
    expect(html).toContain('1 change in this range');
  });

  it('says so when nothing is stored', () => {
    answer.data = {
      host_id: 5,
      start: iso(168),
      end: iso(0),
      polled: true,
      tracked_until: iso(0),
      state_at_start: null,
      reason_at_start: null,
      changes: [],
    };
    const html = renderToStaticMarkup(<HealthLineCard hostId={5} range="7d" />);
    expect(html).toContain('Health over the last 7 days');
    expect(html).toContain('No health change is stored');
  });

  it('names a host the user may not read', () => {
    answer = { isLoading: false, isError: true, error: new ApiError(404, null, 'Host not found') };
    expect(renderToStaticMarkup(<HealthLineCard hostId={5} range="24h" />)).toContain('not in your groups');
  });
});
