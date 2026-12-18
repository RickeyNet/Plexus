import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({ charts: [] as { unit?: string; names: string[]; counts: number[]; second?: string; axes: (string | undefined)[]; marks: string[]; group?: string; window?: readonly [number, number] }[] }));

vi.mock('@/api/inventory', () => ({
  useHostOptions: () => ({
    data: [
      { id: 1, label: 'edge-sw1' },
      { id: 2, label: 'core-rtr1' },
    ],
  }),
}));
vi.mock('@/api/deviceDetail', () => ({ useInterfaceTimeSeries: () => ({ data: undefined }) }));
vi.mock('@/api/metricCompare', () => ({
  // Host 1 has an event inside the sampled span and one a day before it; host 2 has one inside.
  useCompareMarks: (ids: number[]) =>
    ids.map((hostId) => ({
      hostId,
      alerts: hostId === 1 ? [{ id: 1, metric: 'cpu', severity: 'critical', message: '', created_at: '2026-01-01 00:03:00', cleared_at: null }] : [],
      changes: hostId === 1
        ? [{ id: 2, status: 'open', diff_lines_added: 1, diff_lines_removed: 0, detected_at: '2025-12-31T00:00:00Z' }]
        : [{ id: 3, status: 'open', diff_lines_added: 2, diff_lines_removed: 2, detected_at: '2026-01-01T00:05:00Z' }],
      deployments: [],
    })),
  // Two devices sampled at different times, and an interface with its own.
  useCompareData: (series: { kind: string }[]) =>
    series.map((s: { kind: string; hostId?: number }) =>
      s.hostId === 99
        ? { isError: true, error: new Error('Host not found'), data: undefined, refetch: () => undefined }
        : s.kind === 'metric'
        ? { isError: false, data: { data: [{ sampled_at: '2026-01-01 00:07:00', value: 2 }, { sampled_at: '2026-01-01 00:00:00', value: 1 }] } }
        : { isError: false, data: { data: [{ if_index: 3, if_name: 'Gi0/1', sampled_at: '2026-01-01 00:03:00', in_rate_bps: 500 }] } },
    ),
}));
vi.mock('@/lib/timeRange-context', () => ({ useTimeRange: () => ({ range: '6h' }) }));
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: (p: {
    unit?: string; yAxisName?: string; secondAxis?: { name: string }; syncGroup?: string; timeWindow?: readonly [number, number];
    series: { name: string; axis?: string; data: unknown[] }[]; annotations?: { title?: string }[];
  }) => {
    state.charts.push({
      unit: p.yAxisName, names: p.series.map((s) => s.name), counts: p.series.map((s) => s.data.length),
      second: p.secondAxis?.name, axes: p.series.map((s) => s.axis), group: p.syncGroup, window: p.timeWindow, marks: (p.annotations ?? []).map((a) => a.title ?? ''),
    });
    return null;
  },
}));
vi.mock('@/components/PageHelp', () => ({ PageHelp: () => null }));

import { MetricCompare } from './MetricCompare';

const render = (search: string) => {
  state.charts = [];
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[`/metric-compare${search}`]}>
      <MetricCompare />
    </MemoryRouter>,
  );
};

describe('MetricCompare', () => {
  it('asks to pick a metric when the URL names none', () => {
    const html = render('');
    expect(html).toContain('No metrics chosen');
    expect(state.charts).toEqual([]);
  });

  it('draws devices and an interface from the URL on one chart per unit, each on its own sample times', () => {
    const html = render('?s=m:1:cpu_percent&s=m:2:cpu_percent&s=i:1:3:in&s=m:1:bogus');
    expect(state.charts.map(({ unit, names, counts }) => ({ unit, names, counts }))).toEqual([
      { unit: '%', names: ['edge-sw1 · CPU', 'core-rtr1 · CPU'], counts: [2, 2] },
      { unit: 'bps', names: ['edge-sw1 · Gi0/1 in'], counts: [1] },
    ]);
    expect(html).toContain('aria-label="Remove edge-sw1 · CPU"');
    expect(html).not.toContain('bogus');
  });

  it('gives every chart one cursor group and one time window, so both plots mark the same timestamp', () => {
    render('?s=m:1:cpu_percent&s=i:1:3:in');
    expect(state.charts).toHaveLength(2);
    const [a, b] = state.charts;
    expect(a.group).toBe('metric-compare');
    expect(b.group).toBe(a.group);
    expect(a.window).toEqual([Date.UTC(2026, 0, 1, 0, 0), Date.UTC(2026, 0, 1, 0, 7)]);
    expect(b.window).toEqual(a.window);
  });

  it('offers a second axis for exactly two units and draws them on one chart when asked', () => {
    const two = '&s=m:1:cpu_percent&s=i:1:3:in';
    expect(render(`?x=1${two}`)).toContain('Draw both units on one chart with a second axis');
    expect(state.charts).toHaveLength(2);
    const html = render(`?axes=2${two}`);
    expect(html).toContain('checked');
    expect(state.charts).toHaveLength(1);
    expect(state.charts[0].unit).toBe('%');
    expect(state.charts[0].second).toBe('bps');
    expect(state.charts[0].axes).toEqual([undefined, 'second']);
  });

  it('does not offer a second axis for one unit or three, and ignores the link flag then', () => {
    expect(render('?s=m:1:cpu_percent&s=m:2:cpu_percent')).not.toContain('second axis');
    expect(render('?axes=2&s=m:1:cpu_percent&s=m:1:response_time_ms&s=i:1:3:in')).not.toContain('second axis');
    expect(state.charts).toHaveLength(3);
    render('?axes=2&s=m:1:cpu_percent&s=m:2:cpu_percent');
    expect(state.charts).toHaveLength(1);
    expect(state.charts[0].second).toBeUndefined();
  });

  it('marks each chart with the events of its own devices inside the plotted span only', () => {
    render('?s=m:1:cpu_percent&s=m:2:cpu_percent&s=i:1:3:in');
    expect(state.charts.map((c) => c.marks)).toEqual([
      ['edge-sw1: Raised cpu (critical)', 'core-rtr1: Config change (+2 -2)'],
      ['edge-sw1: Raised cpu (critical)'],
    ]);
  });

  it('keeps the other lines and names the series that cannot be read when a link names a removed device', () => {
    const html = render('?s=m:1:cpu_percent&s=m:99:cpu_percent');
    expect(html).toContain('host-99');
    expect(html).toContain('Remove host-99 · CPU');
    expect(state.charts).toHaveLength(1);
    expect(state.charts[0].names).toEqual(['edge-sw1 · CPU', 'host-99 · CPU']);
    expect(state.charts[0].counts).toEqual([2, 0]);
  });

  it('lists a series to remove for each one chosen', () => {
    const html = render('?s=m:2:cpu_percent');
    expect(html.match(/aria-label="Remove /g)).toHaveLength(1);
  });
});
