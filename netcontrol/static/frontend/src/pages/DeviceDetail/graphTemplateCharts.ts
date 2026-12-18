import type { GraphTemplateItem, HostGraph } from '@/api/graphTemplates';
import type { TimeSeries } from '@/lib/echart';

/** One sample of a metric query, as the chart reads it. */
interface Sample {
  sampled_at?: string;
  period_start?: string;
  timestamp?: string;
  val_avg?: number | null;
  value?: number | null;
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

function samplesOf(rows: readonly Sample[] | undefined, last: boolean): { time: string; value: number }[] {
  return (rows ?? []).flatMap((d) => {
    // A sample with no value is left out, not drawn as a measured 0.
    const value = (last ? d.value ?? d.val_avg : d.val_avg ?? d.value) ?? null;
    return value == null ? [] : [{ time: d.sampled_at || d.period_start || d.timestamp || '', value }];
  });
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
    const data = samplesOf(rowsByMetric[item.metric_name], item.consolidation === 'last');
    if (data.length === 0) {
      if (!missing.includes(item.metric_name)) missing.push(item.metric_name);
      continue;
    }
    series.push({
      name: item.label || item.metric_name,
      data,
      color: item.color || undefined,
      area: item.line_type === 'area' || item.line_type === 'stacked_area' ? true : false,
    });
  }
  return { series, missing };
}
