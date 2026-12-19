import { describe, expect, it } from 'vitest';

import { chartTime, hasLegend, legendRight, lineChartTop, showsSymbols } from './chartLayout';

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
