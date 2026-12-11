import { describe, expect, it } from 'vitest';

import { lineChartTop, showsSymbols } from './chartLayout';

describe('lineChartTop', () => {
  it('keeps room above the plot for the y axis name, with one series too', () => {
    expect(lineChartTop(1, '%')).toBe(lineChartTop(2, '%'));
    // The name is 12px high and ends 15px over the plot.
    expect(lineChartTop(1, '%')).toBeGreaterThanOrEqual(27);
  });

  it('gives a chart with one series and no axis name less room than one with a legend', () => {
    expect(lineChartTop(1)).toBeLessThan(lineChartTop(2));
    expect(lineChartTop(1, '')).toBe(lineChartTop(1));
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
