import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

// The test environment has no DOM, so a click cannot be sent: the chart is
// rendered on the server and the "Stats" toggle state is forced instead.
const state = vi.hoisted(() => ({ calls: 0, showStats: false }));

vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  return {
    ...actual,
    // The chart's boolean states in order: saveError, csvError, showStats.
    useState: (initial: unknown) => {
      if (initial === false) {
        state.calls += 1;
        if (state.calls === 3) return [state.showStats, () => {}];
      }
      return (actual.useState as (v: unknown) => unknown)(initial);
    },
  };
});
vi.mock('./useEChart', () => ({
  useEChart: () => {
    state.calls = 0;
    return { current: null };
  },
}));

import { TimeSeriesChart, type TimeSeries } from './echart';

const point = (value: number) => ({ time: '2026-01-01T00:00:00Z', value });
const traffic: TimeSeries[] = [{ name: 'In', data: [point(1_000_000), point(3_000_000)] }];

function draw(props: Partial<React.ComponentProps<typeof TimeSeriesChart>> & { series: TimeSeries[] }): string {
  return renderToStaticMarkup(<TimeSeriesChart {...props} />);
}

describe('TimeSeriesChart Stats table', () => {
  beforeEach(() => {
    state.showStats = false;
  });

  it('shows a Stats button and no table until it is on', () => {
    const html = draw({ series: traffic, yAxisName: 'bps' });
    expect(html).toContain('aria-label="Show chart statistics"');
    expect(html).toContain('aria-pressed="false"');
    expect(html).not.toContain('<table');
  });

  it('shows the table with the button pressed when on', () => {
    state.showStats = true;
    const html = draw({ series: traffic, yAxisName: 'bps' });
    expect(html).toContain('aria-pressed="true"');
    expect(html).toContain('<table');
    for (const h of ['Series', 'Min', 'Avg', 'Max', '95th']) expect(html).toContain(`>${h}</th>`);
  });

  it('formats a bits-per-second chart with its rate unit', () => {
    state.showStats = true;
    const html = draw({ series: traffic, yAxisName: 'bps' });
    expect(html).toContain('>1.0 Mbps</td>');
    expect(html).toContain('>2.0 Mbps</td>');
    expect(html).toContain('>3.0 Mbps</td>');
  });

  it('appends the chart unit to plain numbers', () => {
    state.showStats = true;
    const html = draw({ series: [{ name: 'CPU', data: [point(10), point(20)] }], unit: '%' });
    expect(html).toContain('>10%</td>');
    expect(html).toContain('>15%</td>');
    expect(html).toContain('>20%</td>');
  });

  it('uses the second axis unit for second-axis series', () => {
    state.showStats = true;
    const html = draw({
      series: [{ name: 'Latency', axis: 'second', data: [point(5)] }],
      unit: '%',
      secondAxis: { name: 'ms', unit: ' ms' },
    });
    expect(html).toContain('>5 ms</td>');
    expect(html).not.toContain('5%');
  });

  it('prefers the caller\'s value formatter without adding the unit', () => {
    state.showStats = true;
    const html = draw({ series: [{ name: 'Disk', data: [point(2)] }], unit: '%', valueFormatter: (v) => `${v} GB` });
    expect(html).toContain('>2 GB</td>');
    expect(html).not.toContain('GB%');
  });

  it('keeps a row reading No data for a series with no samples', () => {
    state.showStats = true;
    const html = draw({
      series: [
        { name: 'In', data: [point(1)] },
        { name: 'Out', data: [] },
      ],
    });
    expect(html).toContain('Out');
    expect(html).toContain('>No data</td>');
    expect(html).toContain('<td>Out</td><td colSpan="4"');
  });

  it('has no Stats button or table when downloads are off or there is no data', () => {
    state.showStats = true;
    for (const html of [draw({ series: traffic, noDownload: true }), draw({ series: [{ name: 'In', data: [] }] })]) {
      expect(html).not.toContain('Show chart statistics');
      expect(html).not.toContain('<table');
    }
  });
});
