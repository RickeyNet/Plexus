import { describe, expect, it } from 'vitest';

import {
  MAX_COMPARE_SERIES,
  alertCompareLink,
  deviceCompareLink,
  interfaceCompareLink,
  canShareAxes,
  compareCharts,
  compareMarks,
  interfaceName,
  interfacePoints,
  parseSelection,
  parseSeries,
  seriesKey,
  seriesLabel,
  withSeries,
  withoutSeries,
} from './metricCompare';

const cpu = { kind: 'metric', hostId: 1, metric: 'cpu_percent' } as const;
const ifIn = { kind: 'interface', hostId: 2, ifIndex: 3, field: 'in' } as const;

describe('selection in the URL', () => {
  it('round-trips every series kind', () => {
    for (const s of [cpu, ifIn]) expect(parseSeries(seriesKey(s))).toEqual(s);
  });

  it('drops unreadable, unknown and repeated values from an old or edited link', () => {
    const values = ['m:1:cpu_percent', 'm:1:cpu_percent', 'm:x:cpu_percent', 'm:1:nope', 'i:2:3:sideways', 'i:2:-1:in', 'junk', 'i:2:3:in'];
    expect(parseSelection(values).map(seriesKey)).toEqual(['m:1:cpu_percent', 'i:2:3:in']);
  });

  it('adds a series once and removes only that series', () => {
    let values = withSeries([], cpu);
    values = withSeries(values, ifIn);
    values = withSeries(values, cpu);
    expect(values).toEqual(['m:1:cpu_percent', 'i:2:3:in']);
    expect(withoutSeries(values, cpu)).toEqual(['i:2:3:in']);
    expect(withoutSeries(withoutSeries(values, cpu), ifIn)).toEqual([]);
  });

  it('stops adding at the cap', () => {
    const full = Array.from({ length: MAX_COMPARE_SERIES }, (_, i) => `m:${i + 1}:cpu_percent`);
    expect(withSeries(full, cpu.hostId === 1 ? { ...cpu, hostId: 99 } : cpu)).toEqual(full);
    expect(parseSelection([...full, 'm:50:cpu_percent'])).toHaveLength(MAX_COMPARE_SERIES);
  });
});

describe('compareCharts', () => {
  it('keeps each series on its own sample times and splits charts by unit', () => {
    const a = { name: 'A', data: [{ time: '2026-01-01T00:00:00Z', value: 1 }, { time: '2026-01-01T00:05:00Z', value: 2 }] };
    const b = { name: 'B', data: [{ time: '2026-01-01T00:02:00Z', value: 3 }] };
    const c = { name: 'C', data: [] };
    const charts = compareCharts([
      { unit: '%', series: a },
      { unit: 'bps', series: c },
      { unit: '%', series: b },
    ]);
    expect(charts.map((x) => [x.unit, x.series.map((s) => s.name)])).toEqual([['%', ['A', 'B']], ['bps', ['C']]]);
    expect(charts[0].series[0].data).toHaveLength(2);
    expect(charts[0].series[1].data).toHaveLength(1);
  });

  it('puts two units on one chart with the second on the right axis, only when asked and only for two', () => {
    const e = (unit: string, name: string) => ({ unit, series: { name, data: [] } });
    const two = [e('%', 'A'), e('bps', 'B'), e('%', 'C')];
    expect(compareCharts(two)).toHaveLength(2);
    const [c] = compareCharts(two, true);
    expect(compareCharts(two, true)).toHaveLength(1);
    expect([c.unit, c.secondUnit]).toEqual(['%', 'bps']);
    expect(c.series.map((s) => [s.name, s.axis])).toEqual([['A', undefined], ['C', undefined], ['B', 'second']]);
    expect(compareCharts([e('%', 'A')], true)[0].secondUnit).toBeUndefined();
    expect(compareCharts([e('%', 'A'), e('bps', 'B'), e(' ms', 'C')], true)).toHaveLength(3);
    expect(canShareAxes(['%', 'bps', '%'])).toBe(true);
    expect(canShareAxes(['%'])).toBe(false);
  });

  it('is empty with no series', () => {
    expect(compareCharts([])).toEqual([]);
  });
});

describe('interface rows', () => {
  const rows = [
    { if_index: 3, if_name: 'Gi0/1', sampled_at: 't1', in_rate_bps: 10, out_rate_bps: null, utilization_pct: 1 },
    { if_index: 4, if_name: 'Gi0/2', sampled_at: 't1', in_rate_bps: 99, out_rate_bps: 5, utilization_pct: 2 },
    { if_index: 3, if_name: 'Gi0/1', sampled_at: 't2', in_rate_bps: null, out_rate_bps: 7, utilization_pct: 3 },
    { if_index: 3, if_name: 'Gi0/1', sampled_at: 'bad', in_rate_bps: 8, out_rate_bps: 7, utilization_pct: 3 },
  ];
  const read = (t: string | undefined) => (t === 'bad' ? null : (t ?? null));

  it('picks one interface and field, skipping empty values and unreadable times', () => {
    expect(interfacePoints(ifIn, rows, read)).toEqual([{ time: 't1', value: 10 }]);
    expect(interfacePoints({ ...ifIn, field: 'out' }, rows, read)).toEqual([{ time: 't2', value: 7 }]);
    expect(interfacePoints(ifIn, undefined, read)).toEqual([]);
  });

  it('names the interface from its rows, with a fallback label', () => {
    expect(interfaceName(3, rows)).toBe('Gi0/1');
    expect(interfaceName(9, rows)).toBeUndefined();
    expect(seriesLabel(ifIn, 'edge-1', 'Gi0/1')).toBe('edge-1 · Gi0/1 in');
    expect(seriesLabel(ifIn, 'edge-1')).toBe('edge-1 · if 3 in');
    expect(seriesLabel(cpu, 'edge-1')).toBe('edge-1 · CPU');
  });
});

describe('compareMarks', () => {
  const series = [{ name: 'A', data: [{ time: '2026-01-01T00:00:00Z', value: 1 }, { time: '2026-01-01T01:00:00Z', value: 2 }] }];
  const name = (id: number) => (id === 1 ? 'edge-sw1' : 'core-rtr1');
  const sets = [
    {
      hostId: 1,
      alerts: [
        { id: 1, metric: 'cpu', severity: 'critical', message: '', created_at: '2026-01-01T00:30:00Z', cleared_at: '2026-01-01T03:00:00Z' },
      ],
      changes: [{ id: 2, status: 'open', diff_lines_added: 3, diff_lines_removed: 1, detected_at: '2026-01-01T01:00:00Z' }],
      deployments: [],
    },
    {
      hostId: 2,
      alerts: [],
      changes: [{ id: 3, status: 'open', diff_lines_added: 1, diff_lines_removed: 0, detected_at: '2026-01-01T00:10:00Z' }],
      deployments: [{ id: 4, name: 'ntp', status: 'ok', started_at: '2025-12-31T23:00:00Z', finished_at: null }],
    },
  ];

  it('keeps the marks of the chart devices inside its plotted span, titled with the device', () => {
    const marks = compareMarks({ hostIds: [1], series }, sets, name);
    expect(marks.map((m) => m.title)).toEqual(['edge-sw1: Raised cpu (critical)', 'edge-sw1: Config change (+3 -1)']);
  });

  it('draws the marks of every device of a mixed chart, dropping those outside the range', () => {
    const marks = compareMarks({ hostIds: [1, 2], series }, sets, name);
    expect(marks.map((m) => m.title)).toEqual([
      'edge-sw1: Raised cpu (critical)',
      'edge-sw1: Config change (+3 -1)',
      'core-rtr1: Config change (+1 -0)',
    ]);
  });

  it('has no marks for a device not on the chart, without samples, or without events', () => {
    expect(compareMarks({ hostIds: [3], series }, sets, name)).toEqual([]);
    expect(compareMarks({ hostIds: [1], series: [{ name: 'A', data: [] }] }, sets, name)).toEqual([]);
    expect(compareMarks({ hostIds: [1], series }, [{ hostId: 1, alerts: [], changes: [], deployments: [] }], name)).toEqual([]);
  });

  it('records the devices of each chart, once, also on a shared-axis chart', () => {
    const e = (unit: string, hostId: number) => ({ unit, hostId, series: { name: `${unit}${hostId}`, data: [] } });
    const entries = [e('%', 1), e('bps', 2), e('%', 1)];
    expect(compareCharts(entries).map((c) => c.hostIds)).toEqual([[1], [2]]);
    expect(compareCharts(entries, true)[0].hostIds).toEqual([1, 2]);
  });
});

describe('links into the page', () => {
  const read = (link: string) => parseSelection(new URL(link, 'https://plexus.example.com').searchParams.getAll('s')).map(seriesKey);

  it('opens from a device with its device metrics', () => {
    expect(deviceCompareLink(12)).toBe('/metric-compare?s=m:12:cpu_percent&s=m:12:memory_percent&s=m:12:response_time_ms');
    expect(read(deviceCompareLink(12))).toHaveLength(3);
  });

  it('opens from an interface with its in, out and utilization', () => {
    expect(read(interfaceCompareLink(12, 3))).toEqual(['i:12:3:in', 'i:12:3:out', 'i:12:3:util']);
  });

  it('opens from an alert on the alert metric, or on CPU and memory when the page does not offer it', () => {
    expect(read(alertCompareLink(12, 'packet_loss_pct'))).toEqual(['m:12:packet_loss_pct']);
    expect(read(alertCompareLink(12, 'interface_down'))).toEqual(['m:12:cpu_percent', 'm:12:memory_percent']);
  });

  it('opens from an alert on one interface with that interface, not the device', () => {
    expect(read(alertCompareLink(12, 'interface_down', 3))).toEqual(['i:12:3:in', 'i:12:3:out', 'i:12:3:util']);
    expect(read(alertCompareLink(12, 'interface_down', 0))).toEqual(['i:12:0:in', 'i:12:0:out', 'i:12:0:util']);
    expect(read(alertCompareLink(12, 'interface_down', null))).toEqual(['m:12:cpu_percent', 'm:12:memory_percent']);
  });
});
