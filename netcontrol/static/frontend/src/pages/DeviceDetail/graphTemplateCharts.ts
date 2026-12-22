import type { GraphTemplateItem, HostGraph } from '@/api/graphTemplates';
import type { TimeSeries } from '@/lib/echart';

/** One sample of a metric query, as the chart reads it. */
interface Sample {
  sampled_at?: string;
  period_start?: string;
  timestamp?: string;
  val_avg?: number | null;
  value?: number | null;
  /** The row the sample belongs to (JSON text); "{}" or absent for the host's own value. */
  labels_json?: string;
}

/**
 * The graphs of a host that belong on its device page: those of device-scope
 * templates (no instance key). An interface graph carries the interface's
 * index as its key and is drawn with that interface.
 */
export function deviceGraphs(graphs: readonly HostGraph[] | undefined): HostGraph[] {
  return (graphs ?? []).filter((g) => !g.instance_key && (g.enabled === undefined || Boolean(g.enabled)));
}

/** Series of a template in sort order, each with the metric it plots. */
export function orderedItems(items: readonly GraphTemplateItem[] | undefined): GraphTemplateItem[] {
  return [...(items ?? [])].sort((a, b) => a.sort_order - b.sort_order || a.id - b.id);
}

/** The metric names of items, each once, in first-seen order. */
export function itemMetrics(items: readonly GraphTemplateItem[]): string[] {
  return [...new Set(items.map((i) => i.metric_name))];
}

type Point = { time: string; value: number };

/** The row's name from its labels, '' for the host's own value. */
function rowName(labelsJson: string): string {
  if (!labelsJson || labelsJson === '{}') return '';
  try {
    const labels = JSON.parse(labelsJson) as Record<string, unknown>;
    const name = labels.name ?? labels.interface ?? labels.if_name ?? labels.index;
    if (name != null && String(name) !== '') return String(name);
  } catch {
    // Unreadable labels still separate the rows; fall through to the raw text.
  }
  return labelsJson;
}

/** Samples grouped by row (labels), each oldest first; rows in first-seen order. */
function samplesOf(rows: readonly Sample[] | undefined, last: boolean): { row: string; data: Point[] }[] {
  const byRow = new Map<string, Point[]>();
  for (const d of rows ?? []) {
    // A sample with no value is left out, not drawn as a measured 0.
    const value = (last ? d.value ?? d.val_avg : d.val_avg ?? d.value) ?? null;
    if (value == null) continue;
    const key = d.labels_json || '{}';
    const points = byRow.get(key) ?? [];
    points.push({ time: d.sampled_at || d.period_start || d.timestamp || '', value });
    byRow.set(key, points);
  }
  return [...byRow.entries()].map(([key, data]) => ({
    row: rowName(key),
    data: data.sort((x, y) => x.time.localeCompare(y.time)),
  }));
}

/**
 * One chart series for each template item that has samples, and the
 * metrics that have none in the range (the poller has not recorded them or
 * the device does not report them).
 */
export function templateSeries(
  items: readonly GraphTemplateItem[],
  rowsByMetric: Readonly<Record<string, readonly Sample[] | undefined>>,
): { series: TimeSeries[]; missing: string[] } {
  const series: TimeSeries[] = [];
  const missing: string[] = [];
  for (const item of items) {
    const rows = samplesOf(rowsByMetric[item.metric_name], item.consolidation === 'last');
    if (rows.length === 0) {
      if (!missing.includes(item.metric_name)) missing.push(item.metric_name);
      continue;
    }
    const base = item.label || item.metric_name;
    for (const { row, data } of rows) {
      series.push({
        name: row ? `${base} (${row})` : base,
        data,
        // One colour for several rows would make them indistinguishable.
        color: rows.length === 1 ? item.color || undefined : undefined,
        area: item.line_type === 'area' || item.line_type === 'stacked_area' ? true : false,
      });
    }
  }
  return { series, missing };
}
