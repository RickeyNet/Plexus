import type { HostMarkSet } from '@/api/metricCompare';

import { alertMarks, configChangeMarks, deploymentMarks, marksWithin } from './alertMarks';
import type { ChartAnnotation, TimeSeries } from './echart';

/**
 * The series of the metric comparison page. A series is one metric of one
 * device (`m:12:cpu_percent`) or one direction of one interface
 * (`i:12:3:in`); the page keeps them as repeated `s=` URL parameters.
 */
export type CompareSeries =
  | { kind: 'metric'; hostId: number; metric: string }
  | { kind: 'interface'; hostId: number; ifIndex: number; field: InterfaceField };

export type InterfaceField = 'in' | 'out' | 'util';

/** The cursor group of the page's charts: pointing at one marks the same time on the rest. */
export const COMPARE_CURSOR_GROUP = 'metric-compare';

/** The most series on one page: each is a query and a line. */
export const MAX_COMPARE_SERIES = 12;

/** The device metrics the page offers, with the unit their values are drawn in. */
export const COMPARE_METRICS: readonly { metric: string; label: string; unit: string }[] = [
  { metric: 'cpu_percent', label: 'CPU', unit: '%' },
  { metric: 'memory_percent', label: 'Memory', unit: '%' },
  { metric: 'response_time_ms', label: 'Response time', unit: ' ms' },
  { metric: 'packet_loss_pct', label: 'Packet loss', unit: '%' },
];

export const INTERFACE_FIELDS: readonly { field: InterfaceField; label: string; unit: string }[] = [
  { field: 'in', label: 'In', unit: 'bps' },
  { field: 'out', label: 'Out', unit: 'bps' },
  { field: 'util', label: 'Utilization', unit: '%' },
];

const METRIC_UNITS = new Map(COMPARE_METRICS.map((m) => [m.metric, m.unit]));
const FIELD_UNITS = new Map(INTERFACE_FIELDS.map((f) => [f.field, f.unit]));

export function seriesKey(s: CompareSeries): string {
  return s.kind === 'metric' ? `m:${s.hostId}:${s.metric}` : `i:${s.hostId}:${s.ifIndex}:${s.field}`;
}

/** The series a URL value names; null for a value that is not one (an old or hand-edited link). */
export function parseSeries(raw: string): CompareSeries | null {
  const parts = raw.split(':');
  const hostId = Number(parts[1]);
  if (!Number.isInteger(hostId) || hostId <= 0) return null;
  if (parts[0] === 'm' && parts.length === 3 && METRIC_UNITS.has(parts[2])) {
    return { kind: 'metric', hostId, metric: parts[2] };
  }
  if (parts[0] === 'i' && parts.length === 4) {
    const ifIndex = Number(parts[2]);
    const field = parts[3] as InterfaceField;
    if (Number.isInteger(ifIndex) && ifIndex >= 0 && FIELD_UNITS.has(field)) {
      return { kind: 'interface', hostId, ifIndex, field };
    }
  }
  return null;
}

/** The series of a URL's `s=` values: unreadable and repeated ones dropped, at most the cap. */
export function parseSelection(values: readonly string[]): CompareSeries[] {
  const seen = new Set<string>();
  const out: CompareSeries[] = [];
  for (const v of values) {
    const s = parseSeries(v);
    if (!s || seen.has(seriesKey(s))) continue;
    seen.add(seriesKey(s));
    out.push(s);
    if (out.length >= MAX_COMPARE_SERIES) break;
  }
  return out;
}

export function seriesUnit(s: CompareSeries): string {
  return (s.kind === 'metric' ? METRIC_UNITS.get(s.metric) : FIELD_UNITS.get(s.field)) ?? '';
}

export function seriesLabel(s: CompareSeries, hostName: string, ifName?: string): string {
  if (s.kind === 'metric') {
    const m = COMPARE_METRICS.find((x) => x.metric === s.metric);
    return `${hostName} · ${m?.label ?? s.metric}`;
  }
  const f = INTERFACE_FIELDS.find((x) => x.field === s.field);
  return `${hostName} · ${ifName || `if ${s.ifIndex}`} ${f?.label.toLowerCase() ?? s.field}`;
}

export interface CompareChart {
  /** `bps`, `%`, ` ms`: what every series of the chart is measured in (on the left axis). */
  unit: string;
  series: TimeSeries[];
  /** The devices whose series the chart draws, each once. */
  hostIds: number[];
  /** The unit of the series on the right axis, when the chart carries two units. */
  secondUnit?: string;
}

/**
 * The charts for series with their points: one per unit, so a percentage and
 * a rate never share a value axis. Each series keeps its own sample times;
 * the chart's time axis puts them on one timeline. A series with no points
 * stays, so its legend entry says it has none. With `secondAxis` and exactly
 * two units the two share one chart, the second unit on a right axis; with
 * any other number of units the option does nothing.
 */
export function compareCharts(
  entries: readonly { unit: string; series: TimeSeries; hostId?: number }[],
  secondAxis = false,
): CompareChart[] {
  const byUnit = new Map<string, CompareChart>();
  for (const e of entries) {
    const chart = byUnit.get(e.unit) ?? { unit: e.unit, series: [], hostIds: [] };
    chart.series.push(e.series);
    if (e.hostId != null && !chart.hostIds.includes(e.hostId)) chart.hostIds.push(e.hostId);
    byUnit.set(e.unit, chart);
  }
  const charts = [...byUnit.values()];
  if (secondAxis && charts.length === 2) {
    const [left, right] = charts;
    return [
      {
        unit: left.unit,
        secondUnit: right.unit,
        hostIds: [...new Set([...left.hostIds, ...right.hostIds])],
        series: [...left.series, ...right.series.map((s) => ({ ...s, axis: 'second' as const }))],
      },
    ];
  }
  return charts;
}

/**
 * The event marks of one chart: the alerts, config changes and deployments of
 * the devices it draws, each titled with its device ("edge-sw1: Raised cpu
 * (critical)"), and only those inside the span its own series plot, so an event
 * of another time never stretches the axis and a chart without samples has
 * none.
 */
export function compareMarks(
  chart: Pick<CompareChart, 'hostIds' | 'series'>,
  sets: readonly HostMarkSet[],
  hostName: (id: number) => string,
): ChartAnnotation[] {
  const marks: ChartAnnotation[] = [];
  for (const set of sets) {
    if (!chart.hostIds.includes(set.hostId)) continue;
    const own = [...alertMarks(set.alerts), ...configChangeMarks(set.changes), ...deploymentMarks(set.deployments)];
    for (const m of own) marks.push({ ...m, title: `${hostName(set.hostId)}: ${m.title ?? ''}` });
  }
  return marksWithin(marks, chart.series);
}

/** Whether the page can draw its units on one chart with a second axis: exactly two units. */
export function canShareAxes(units: readonly string[]): boolean {
  return new Set(units).size === 2;
}

/** The URL values of a selection with one series added (no change when it is there or the cap is reached). */
export function withSeries(values: readonly string[], add: CompareSeries): string[] {
  const current = parseSelection(values);
  if (current.length >= MAX_COMPARE_SERIES || current.some((s) => seriesKey(s) === seriesKey(add))) {
    return current.map(seriesKey);
  }
  return [...current.map(seriesKey), seriesKey(add)];
}

export function withoutSeries(values: readonly string[], drop: CompareSeries): string[] {
  return parseSelection(values).map(seriesKey).filter((k) => k !== seriesKey(drop));
}

export interface InterfaceRow {
  if_index: number;
  if_name?: string;
  sampled_at: string;
  in_rate_bps?: number | null;
  out_rate_bps?: number | null;
  utilization_pct?: number | null;
}

const FIELD_VALUE: Record<InterfaceField, 'in_rate_bps' | 'out_rate_bps' | 'utilization_pct'> = {
  in: 'in_rate_bps',
  out: 'out_rate_bps',
  util: 'utilization_pct',
};

/**
 * One series' points, oldest first, from what its query returned (`rows` of
 * `/metrics/query`, newest first, or `data` of `/metrics/interfaces`, oldest
 * first). Samples with no value are skipped; `time` is read by `readTime`.
 */
export function interfacePoints(
  s: Extract<CompareSeries, { kind: 'interface' }>,
  rows: readonly InterfaceRow[] | undefined,
  readTime: (raw: string | undefined) => string | null,
) {
  const key = FIELD_VALUE[s.field];
  return (rows ?? []).flatMap((r) => {
    const value = r[key];
    const time = r.if_index === s.ifIndex ? readTime(r.sampled_at) : null;
    return value != null && time ? [{ time, value }] : [];
  });
}

/** The name an interface series' rows give the interface, if any row does. */
export function interfaceName(ifIndex: number, rows: readonly InterfaceRow[] | undefined): string | undefined {
  return (rows ?? []).find((r) => r.if_index === ifIndex && r.if_name)?.if_name;
}

/** The page's own path. */
export const METRIC_COMPARE_PATH = '/metric-compare';

function compareLink(series: readonly CompareSeries[]): string {
  const query = new URLSearchParams();
  for (const s of series) query.append('s', seriesKey(s));
  return `${METRIC_COMPARE_PATH}?${query.toString().replace(/%3A/g, ':')}`;
}

/** The comparison opened from a device: its CPU, memory and response time. */
export function deviceCompareLink(hostId: number): string {
  return compareLink(
    ['cpu_percent', 'memory_percent', 'response_time_ms'].map((metric) => ({ kind: 'metric', hostId, metric })),
  );
}

/** The comparison opened from an interface: its in, out and utilization. */
export function interfaceCompareLink(hostId: number, ifIndex: number): string {
  return compareLink((['in', 'out', 'util'] as const).map((field) => ({ kind: 'interface', hostId, ifIndex, field })));
}

/**
 * The comparison opened from an alert: an alert on one interface (`ifIndex`
 * known) opens that interface's in, out and utilization; otherwise the metric
 * the alert is on when the page offers it, else the device's CPU and memory, so
 * the link always lands on lines.
 */
export function alertCompareLink(hostId: number, metric: string, ifIndex?: number | null): string {
  if (ifIndex != null && Number.isInteger(ifIndex) && ifIndex >= 0) return interfaceCompareLink(hostId, ifIndex);
  const known = COMPARE_METRICS.some((m) => m.metric === metric);
  return compareLink(
    (known ? [metric] : ['cpu_percent', 'memory_percent']).map((m) => ({ kind: 'metric', hostId, metric: m })),
  );
}
