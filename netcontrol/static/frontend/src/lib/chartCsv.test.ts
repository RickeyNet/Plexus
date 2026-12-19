// CSV export of a chart's displayed series: UTC timestamps in order, unique headers,
// blank cells for missing samples, and escaping through the shared CSV writer.
import { describe, expect, it, vi } from 'vitest';

import { chartSeriesCsv, chartSeriesRows, downloadChartCsv } from './chartCsv';

const p = (time: string, value: number) => ({ time, value });

describe('chartSeriesRows', () => {
  it('joins series on time, in time order, with blanks for missing samples', () => {
    const rows = chartSeriesRows([
      { name: 'in', data: [p('2026-01-01T00:05:00Z', 2), p('2026-01-01T00:00:00Z', 1)] },
      { name: 'out', data: [p('2026-01-01T00:10:00Z', 9), p('2026-01-01T00:05:00Z', 0)] },
    ]);
    expect(rows).toEqual([
      ['Time (UTC)', 'in', 'out'],
      ['2026-01-01T00:00:00.000Z', 1, null],
      ['2026-01-01T00:05:00.000Z', 2, 0],
      ['2026-01-01T00:10:00.000Z', null, 9],
    ]);
  });

  it('keeps a real zero and leaves NaN blank in the text', () => {
    const csv = chartSeriesCsv([{ name: 'a', data: [p('2026-01-01T00:00:00Z', 0), p('2026-01-01T00:01:00Z', NaN)] }]);
    expect(csv).toBe('Time (UTC),a\r\n2026-01-01T00:00:00.000Z,0\r\n2026-01-01T00:01:00.000Z,\r\n');
  });

  it('makes duplicate and blank names unique headers', () => {
    const rows = chartSeriesRows([
      { name: 'cpu', data: [] },
      { name: 'cpu', data: [] },
      { name: '  ', data: [] },
    ]);
    expect(rows[0]).toEqual(['Time (UTC)', 'cpu', 'cpu (2)', 'Series 3']);
  });

  it('keeps headers unique when a series is already named like a generated one', () => {
    const rows = chartSeriesRows([
      { name: 'cpu', data: [] },
      { name: 'cpu', data: [] },
      { name: 'cpu (2)', data: [] },
      { name: 'cpu', data: [] },
    ]);
    expect(rows[0]).toEqual(['Time (UTC)', 'cpu', 'cpu (2)', 'cpu (2) (2)', 'cpu (3)']);
  });

  it('gives only a header for no samples, and keeps unreadable times after real ones', () => {
    expect(chartSeriesRows([{ name: 'a', data: [] }])).toEqual([['Time (UTC)', 'a']]);
    const rows = chartSeriesRows([{ name: 'a', data: [p('not a time', 1), p('2026-01-01T00:00:00Z', 2)] }]);
    expect(rows.slice(1)).toEqual([['2026-01-01T00:00:00.000Z', 2], ['not a time', 1]]);
  });
});

describe('chartSeriesCsv escaping', () => {
  it('quotes names with commas and quotes, and defuses a formula name', () => {
    const csv = chartSeriesCsv([
      { name: 'Gi0/1, "uplink"', data: [p('2026-01-01T00:00:00Z', -1.5)] },
      { name: '=SUM(A1)', data: [] },
    ]);
    expect(csv).toBe('Time (UTC),"Gi0/1, ""uplink""",\'=SUM(A1)\r\n2026-01-01T00:00:00.000Z,-1.5,\r\n');
  });
});

describe('downloadChartCsv', () => {
  it('saves under a safe .csv name', () => {
    const link = { href: '', download: '', style: {}, click: vi.fn(), remove: vi.fn() };
    vi.stubGlobal('document', { createElement: () => link, body: { appendChild: vi.fn() } });
    vi.stubGlobal('URL', { createObjectURL: () => 'blob:x', revokeObjectURL: vi.fn() });
    downloadChartCsv([{ name: 'a', data: [p('2026-01-01T00:00:00Z', 1)] }], 'CPU / edge sw1');
    expect(link.download).toBe('CPU-edge-sw1.csv');
    expect(link.click).toHaveBeenCalledOnce();
    vi.unstubAllGlobals();
  });
});

describe('chartSeriesRows shifted series', () => {
  it('says in the header that the times were moved forward', () => {
    const rows = chartSeriesRows([
      { name: 'cpu', data: [p('2026-01-02T00:00:00Z', 1)] },
      { name: 'cpu (previous)', shifted: true, data: [p('2026-01-02T00:00:00Z', 2)] },
    ]);
    expect(rows[0]).toEqual(['Time (UTC)', 'cpu', 'cpu (previous) - time moved forward']);
  });
});
