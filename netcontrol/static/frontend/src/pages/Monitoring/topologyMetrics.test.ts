import { describe, expect, it } from 'vitest';

import type { TopologyAvailabilityEntity, TopologyEntityMetricSample, TopologyEntityValueSeries } from '@/api/monitoring';

import { entityMetricCharts, entityValueCharts, formatTraffic, hasEntityMetrics } from './topologyMetrics';

function sample(at: string, values: Partial<TopologyEntityMetricSample>): TopologyEntityMetricSample {
  return { sampled_at: at, latency_ms: null, jitter_ms: null, loss_pct: null, in_bps: null, out_bps: null, ...values };
}

describe('entityMetricCharts', () => {
  it('charts the traffic of a tunnel and nothing else', () => {
    const charts = entityMetricCharts([
      sample('2026-01-01 00:00:00', { in_bps: 1200000, out_bps: 300000 }),
      sample('2026-01-01 01:00:00', { in_bps: 800000, out_bps: 100000 }),
    ]);
    expect(charts.map((c) => c.key)).toEqual(['traffic']);
    expect(charts[0].series.map((s) => s.name)).toEqual(['In', 'Out']);
    expect(charts[0].series[0].data[0]).toEqual({ time: '2026-01-01T00:00:00.000Z', value: 1200000 });
    expect(charts[0].valueFormatter?.(1200000)).toBe('1.2 Mbps');
  });

  it('gives a gateway its latency and loss charts but no empty traffic chart', () => {
    const charts = entityMetricCharts([sample('2026-01-01 00:00:00', { latency_ms: 4.2, jitter_ms: 0.3, loss_pct: 0 })]);
    expect(charts.map((c) => c.key)).toEqual(['delay', 'loss']);
    expect(charts[0].valueFormatter).toBeUndefined();
  });

  it('draws nothing without samples', () => {
    expect(entityMetricCharts([])).toEqual([]);
  });
});

describe('entityValueCharts', () => {
  function series(metric: string, label: string, unit: string, values: (number | null)[]): TopologyEntityValueSeries {
    return {
      metric,
      label,
      unit,
      samples: values.map((value, i) => ({ sampled_at: `2026-01-10 0${i}:00:00`, value })),
      daily: [],
    };
  }

  it('draws one chart per value, in the order given, with its unit', () => {
    const charts = entityValueCharts([
      series('vsphere_cpu_pct', 'CPU used', '%', [10, 25]),
      series('vsphere_disk_latency_ms', 'Disk latency', 'ms', [4, 12]),
      series('vsphere_storage_used_bytes', 'Storage used', 'bytes', [2e12, 3e12]),
      series('vsphere_net_in_bps', 'Network traffic in', 'bps', [1200000, 800000]),
    ]);
    expect(charts.map((chart) => chart.title)).toEqual([
      'CPU used (%)',
      'Disk latency (ms)',
      'Storage used',
      'Network traffic in',
    ]);
    expect(charts.map((chart) => chart.unit)).toEqual(['%', ' ms', undefined, undefined]);
    const [cpu, latency, storage, traffic] = charts;
    expect(latency.series[0].name).toBe('Disk latency');
    expect(cpu.series[0].data).toEqual([
      { time: '2026-01-10T00:00:00.000Z', value: 10 },
      { time: '2026-01-10T01:00:00.000Z', value: 25 },
    ]);
    expect(cpu.series[0].gaps).toEqual([]);
    expect(cpu.valueFormatter).toBeUndefined();
    expect(storage.valueFormatter?.(2e12)).toMatch(/B$/);
    expect(traffic.valueFormatter?.(1200000)).toBe('1.2 Mbps');
  });

  it('keeps a value that was not read as a gap, never as a zero', () => {
    const [chart] = entityValueCharts([series('vsphere_disk_latency_ms', 'Disk latency', 'ms', [4, null, 6])]);
    expect(chart.series[0].data.map((p) => p.value)).toEqual([4, 6]);
    expect(chart.series[0].gaps).toEqual(['2026-01-10T01:00:00.000Z']);
  });

  it('draws no chart for a value never read in the period', () => {
    expect(entityValueCharts([series('vsphere_disk_latency_ms', 'Disk latency', 'ms', [null, null])])).toEqual([]);
    expect(entityValueCharts([])).toEqual([]);
  });
});

describe('formatTraffic and hasEntityMetrics', () => {
  const entity = { avg_latency_ms: null, avg_in_bps: null, avg_out_bps: null } as unknown as TopologyAvailabilityEntity;

  it('formats the mean rates', () => {
    expect(formatTraffic(1500000, 0)).toBe('1.5 Mbps in / 0 bps out');
    expect(formatTraffic(null, undefined)).toBe('-');
  });

  it('offers measurements only for an entity with any', () => {
    expect(hasEntityMetrics(entity)).toBe(false);
    expect(hasEntityMetrics({ ...entity, avg_in_bps: 0 })).toBe(true);
    expect(hasEntityMetrics({ ...entity, avg_latency_ms: 4.2 })).toBe(true);
    expect(hasEntityMetrics({ ...entity, has_values: true })).toBe(true);
    expect(hasEntityMetrics({ ...entity, has_values: false })).toBe(false);
  });
});
