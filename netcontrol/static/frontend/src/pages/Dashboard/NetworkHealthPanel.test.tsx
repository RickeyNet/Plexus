// The Dashboard's Network Health panel, rendered without a DOM with invented
// data: the figure, a changing trend, and missing history.
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NetworkHealth } from '@/api/dashboard';
import type { TimeSeries } from '@/lib/echart';

import { NetworkHealthPanel } from './NetworkHealthPanel';

const state = vi.hoisted(() => ({
  health: undefined as NetworkHealth | undefined,
  hours: [] as number[],
  series: [] as TimeSeries[],
}));

vi.mock('@/api/dashboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/dashboard')>()),
  useNetworkHealth: (hours: number) => {
    state.hours.push(hours);
    return { data: state.health, isPending: false, error: null };
  },
}));
vi.mock('@/lib/timeRange-context', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/timeRange-context')>()),
  useTimeRange: () => ({ range: '7d', setRange: vi.fn() }),
}));
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: ({ series }: { series: TimeSeries[] }) => {
    state.series = series;
    return <div>chart</div>;
  },
}));

function health(over: Partial<NetworkHealth>): NetworkHealth {
  return {
    hours: 168,
    start: '2026-01-01T00:00:00Z',
    end: '2026-01-08T00:00:00Z',
    hosts: 0,
    known: 0,
    healthy: 0,
    score: null,
    current: {},
    points: [],
    ...over,
  };
}

beforeEach(() => {
  state.health = undefined;
  state.hours = [];
  state.series = [];
});

describe('NetworkHealthPanel', () => {
  it('shows the figure and draws the change, without the stretches with no history', () => {
    state.health = health({
      hosts: 5,
      known: 4,
      healthy: 3,
      score: 75,
      points: [
        { at: '2026-01-02T00:00:00Z', score: null, hosts: 0 },
        { at: '2026-01-03T00:00:00Z', score: 100, hosts: 4 },
        { at: '2026-01-04T00:00:00Z', score: 75, hosts: 4 },
      ],
    });
    const html = renderToStaticMarkup(<NetworkHealthPanel />);
    expect(state.hours).toEqual([168]);
    expect(html).toContain('75%');
    expect(html).toContain('3 of 4 devices; 1 more with no health history yet');
    expect(state.series[0].data.map((p) => p.value)).toEqual([100, 75]);
  });

  it('says there is no history rather than showing 0%', () => {
    state.health = health({
      hosts: 2,
      points: [{ at: '2026-01-02T00:00:00Z', score: null, hosts: 0 }],
    });
    const html = renderToStaticMarkup(<NetworkHealthPanel />);
    expect(html).toContain('No health history in the last 7 days');
    expect(html).not.toContain('0%');
    expect(html).not.toContain('chart');
  });
});
