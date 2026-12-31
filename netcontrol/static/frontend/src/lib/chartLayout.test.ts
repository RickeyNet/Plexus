import { describe, expect, it } from 'vitest';

import { chartTime, hasLegend, linePoints, markLabels, legendRight, lineChartTop, resetZoomRoom, showsSymbols } from './chartLayout';

describe('linePoints', () => {
  const data = [
    { time: '2026-01-10T00:00:00.000Z', value: 4 },
    { time: '2026-01-10T02:00:00.000Z', value: 6 },
  ];

  it('passes the values on as they are without gaps', () => {
    expect(linePoints(data)).toEqual(data.map((p) => [chartTime(p.time), p.value]));
    expect(linePoints(data, [])).toEqual(linePoints(data));
  });

  it('puts a point with no value at each gap, in time order, so the line breaks there', () => {
    const points = linePoints(data, ['2026-01-10T03:00:00.000Z', '2026-01-10T01:00:00.000Z']);
    expect(points.map((p) => p[1])).toEqual([4, null, 6, null]);
    expect(points[1][0]).toBe(chartTime('2026-01-10T01:00:00.000Z'));
  });
});

describe('lineChartTop', () => {
  it('keeps a button row free on a bare single-series chart with download buttons', () => {
    expect(lineChartTop(1, undefined, true)).toBeGreaterThanOrEqual(28);
    expect(lineChartTop(1, undefined, true)).toBeGreaterThan(lineChartTop(1));
    expect(lineChartTop(2, '%', true)).toBe(lineChartTop(2, '%'));
  });

  it('keeps room above the plot for the y axis name, with one series too', () => {
    // The name is 12px high and ends 15px over the plot.
    expect(lineChartTop(1, '%')).toBeGreaterThanOrEqual(27);
  });

  it('gives a chart with one series and no axis name less room than one with a legend', () => {
    expect(lineChartTop(1)).toBeLessThan(lineChartTop(2));
    expect(lineChartTop(1, '')).toBe(lineChartTop(1));
  });

  it('puts the legend on a line of its own above the y axis name', () => {
    // A legend entry is 14px high; on the line of the name they overlap.
    expect(lineChartTop(2, '%') - lineChartTop(1, '%')).toBeGreaterThanOrEqual(20);
    expect(lineChartTop(2, '%')).toBeGreaterThan(lineChartTop(2));
  });
});

describe('hasLegend', () => {
  it('names the series only when there are several', () => {
    expect([0, 1, 2, 5].map(hasLegend)).toEqual([false, false, true, true]);
  });
});

describe('chartTime', () => {
  const noon = Date.UTC(2026, 0, 1, 12, 0, 0);

  it('reads a backend time with no zone as UTC, not as the local time of the viewer', () => {
    expect(chartTime('2026-01-01 12:00:00')).toBe(noon);
    expect(chartTime('2026-01-01T12:00:00')).toBe(noon);
  });

  it('gives the same instant for every form the backend writes', () => {
    expect(chartTime('2026-01-01T12:00:00Z')).toBe(noon);
    expect(chartTime('2026-01-01T12:00:00.000000+00:00')).toBe(noon);
    expect(chartTime('2026-01-01 12:00:00.000000+00')).toBe(noon);
    expect(chartTime('2026-01-01T05:00:00-07:00')).toBe(noon);
  });

  it('keeps a bare day on that calendar day for the viewer', () => {
    expect(chartTime('2026-01-01')).toBe(new Date(2026, 0, 1).getTime());
  });

  it('passes on text that is not a time', () => {
    expect(chartTime('')).toBe('');
    expect(chartTime('soon')).toBe('soon');
  });
});

describe('showsSymbols', () => {
  it('marks the only sample of a series, which has no line to show it', () => {
    expect(showsSymbols([{ time: '2026-01-01 12:00:00', value: 4 }])).toBe(true);
  });

  it('draws a series of several samples as a bare line', () => {
    expect(showsSymbols([])).toBe(false);
    expect(showsSymbols([1, 2])).toBe(false);
  });
});

describe('legendRight', () => {
  it('ends the legend before the PNG button, so its page arrows stay clickable', () => {
    expect(legendRight(false)).toBe(0);
    // Unmeasured: room for the PNG, CSV and Stats buttons.
    expect(legendRight(true)).toBeGreaterThanOrEqual(128);
  });

  it('follows the measured width of the buttons, so a wider button still gets its room', () => {
    expect(legendRight(true, 200)).toBeGreaterThanOrEqual(200);
    expect(legendRight(true, 90)).toBeGreaterThanOrEqual(90);
    expect(legendRight(true, 200)).toBeGreaterThan(legendRight(true, 90));
    expect(legendRight(false, 200)).toBe(0);
  });
});

describe('resetZoomRoom', () => {
  it('is 0 when the button is not shown and a default until it is measured', () => {
    expect(resetZoomRoom(false, 120)).toBe(0);
    expect(resetZoomRoom(true)).toBeGreaterThan(0);
  });

  it('follows the measured width, so a longer label or bigger font keeps its room', () => {
    expect(resetZoomRoom(true, 140)).toBeGreaterThanOrEqual(140);
    expect(resetZoomRoom(true, 140)).toBeGreaterThan(resetZoomRoom(true, 70));
  });
});

describe('markLabels', () => {
  const m = (time: number, title: string) => ({ time, title });
  const long = 'Raised cpu (critical)';
  it('merges a close run into the first and keeps lone marks', () => {
    // 1000px over 100000ms: 100ms per px.
    expect(markLabels([m(0, 'A'), m(1000, 'B'), m(1500, 'C'), m(90000, 'D')], 0, 100000, 1000)).toEqual([
      'A +2',
      '',
      '',
      'D',
    ]);
  });
  it('merges long titles 10% apart on a narrow chart, keeps them apart on a wide one', () => {
    const marks = [m(0, long), m(10000, long)];
    expect(markLabels(marks, 0, 100000, 400)).toEqual([`${long} +1`, '']);
    expect(markLabels(marks, 0, 100000, 2000)).toEqual([long, long]);
  });
  it('lets zooming in spread a run so each title prints', () => {
    const marks = [m(40000, long), m(42000, long)];
    expect(markLabels(marks, 0, 100000, 600)).toEqual([`${long} +1`, '']);
    expect(markLabels(marks, 39000, 43000, 600)).toEqual([long, long]);
  });
  it('leaves marks outside the shown range and an unknown range alone', () => {
    expect(markLabels([m(0, 'A'), m(1, 'B')], 0, 0, 600)).toEqual(['A', 'B']);
    expect(markLabels([m(0, 'A'), m(5, 'B'), m(60000, 'C')], 50000, 70000, 600)).toEqual(['A', 'B', 'C']);
  });
  it('merges by time not by input order', () => {
    expect(markLabels([m(2000, 'late'), m(0, 'early')], 0, 100000, 1000)).toEqual(['', 'early +1']);
  });
});
