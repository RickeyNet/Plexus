import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({ charts: [] as { unit?: string; names: string[]; counts: number[] }[] }));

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
  // Two devices sampled at different times, and an interface with its own.
  useCompareData: (series: { kind: string }[]) =>
    series.map((s) =>
      s.kind === 'metric'
        ? { isError: false, data: { data: [{ sampled_at: '2026-01-01 00:07:00', value: 2 }, { sampled_at: '2026-01-01 00:00:00', value: 1 }] } }
        : { isError: false, data: { data: [{ if_index: 3, if_name: 'Gi0/1', sampled_at: '2026-01-01 00:03:00', in_rate_bps: 500 }] } },
    ),
}));
vi.mock('@/lib/timeRange-context', () => ({ useTimeRange: () => ({ range: '6h' }) }));
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: (p: { unit?: string; yAxisName?: string; series: { name: string; data: unknown[] }[] }) => {
    state.charts.push({ unit: p.yAxisName, names: p.series.map((s) => s.name), counts: p.series.map((s) => s.data.length) });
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
    expect(state.charts).toEqual([
      { unit: '%', names: ['edge-sw1 · CPU', 'core-rtr1 · CPU'], counts: [2, 2] },
      { unit: 'bps', names: ['edge-sw1 · Gi0/1 in'], counts: [1] },
    ]);
    expect(html).toContain('aria-label="Remove edge-sw1 · CPU"');
    expect(html).not.toContain('bogus');
  });

  it('lists a series to remove for each one chosen', () => {
    const html = render('?s=m:2:cpu_percent');
    expect(html.match(/aria-label="Remove /g)).toHaveLength(1);
  });
});
