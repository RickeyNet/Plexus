/**
 * IP SLA operation statistics and sensor readings on the device Overview
 * (docs/monitoring.md#ip-sla-statistics-and-sensor-readings): the per-item
 * series the poll stores, one line per operation or sensor.
 */
import type { MetricQueryResult } from '@/api/deviceDetail';
import type { TimeSeries } from '@/lib/echart';

export interface MeasuredChart {
  metric: string;
  title: string;
  unit: string;
  yMin?: number;
  yMax?: number;
}

export const IP_SLA_CHARTS: MeasuredChart[] = [
  { metric: 'ip_sla_rtt_ms', title: 'Round-trip time (ms)', unit: 'ms', yMin: 0 },
  { metric: 'ip_sla_jitter_ms', title: 'Jitter (ms)', unit: 'ms', yMin: 0 },
  { metric: 'ip_sla_loss_pct', title: 'Loss (%)', unit: '%', yMin: 0, yMax: 100 },
  { metric: 'ip_sla_mos', title: 'MOS', unit: 'MOS', yMin: 1, yMax: 5 },
];

export const SENSOR_CHARTS: MeasuredChart[] = [
  { metric: 'sensor_temperature_c', title: 'Temperature (°C)', unit: '°C' },
  { metric: 'sensor_voltage_v', title: 'Voltage (V)', unit: 'V' },
  { metric: 'sensor_current_a', title: 'Current (A)', unit: 'A' },
];

function seriesName(labelsJson: string): string {
  try {
    const labels = JSON.parse(labelsJson) as { name?: string; index?: string };
    return labels.name || (labels.index ? `#${labels.index}` : 'value');
  } catch {
    return 'value';
  }
}

/** One series per label set (operation or sensor), oldest point first,
 *  named by its `name` label; the unlabelled whole-host rows left out. */
export function labelledSeries(result: MetricQueryResult | undefined): TimeSeries[] {
  const byLabels = new Map<string, { time: string; value: number }[]>();
  for (const row of result?.data ?? []) {
    const labels = row.labels_json || '{}';
    if (labels === '{}') continue;
    const value = row.val_avg ?? row.value;
    if (value == null) continue;
    const time = row.sampled_at || row.period_start || row.timestamp || '';
    const points = byLabels.get(labels) ?? [];
    points.push({ time, value });
    byLabels.set(labels, points);
  }
  return [...byLabels.entries()]
    .map(([labels, data]) => ({
      name: seriesName(labels),
      data: data.sort((a, b) => a.time.localeCompare(b.time)),
    }))
    .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
}

export interface MeasuredChartSeries {
  chart: MeasuredChart;
  series: TimeSeries[];
}

/** The charts with at least one point; ``results`` in the order of ``charts``. */
export function chartsWithPoints(
  charts: MeasuredChart[],
  results: (MetricQueryResult | undefined)[],
): MeasuredChartSeries[] {
  return charts
    .map((chart, i) => ({ chart, series: labelledSeries(results[i]) }))
    .filter((c) => c.series.some((s) => s.data.length > 0));
}
