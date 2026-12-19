import { useMemo, useState } from 'react';
import { useSearchParams } from 'react-router';

import { useInterfaceTimeSeries } from '@/api/deviceDetail';
import { useHostOptions } from '@/api/inventory';
import { useCompareData, useCompareMarks } from '@/api/metricCompare';
import { EmptyState } from '@/components/EmptyState';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { QueryError } from '@/components/QueryError';
import { chartTime } from '@/lib/chartLayout';
import { sharedTimeWindow } from '@/lib/chartSync';
import { parseBackendDate } from '@/lib/datetime';
import { TimeSeriesChart } from '@/lib/echart';
import {
  COMPARE_CURSOR_GROUP,
  COMPARE_METRICS,
  INTERFACE_FIELDS,
  MAX_COMPARE_SERIES,
  type CompareSeries,
  type InterfaceField,
  type InterfaceRow,
  canShareAxes,
  compareCharts,
  compareMarks,
  interfaceName,
  interfacePoints,
  parseSelection,
  seriesKey,
  seriesLabel,
  seriesUnit,
  withSeries,
  withoutSeries,
} from '@/lib/metricCompare';
import { metricPoints } from '@/lib/metricPoints';
import { useTimeRange } from '@/lib/timeRange-context';

const readTime = (raw: string | undefined) => parseBackendDate(raw)?.toISOString() ?? null;

/**
 * Metrics side by side: the metrics of several devices and interfaces on one
 * timeline. The selection is the `s=` values of the URL, so a copied link
 * shows the same lines; the time range is the page's own `?range=`.
 */
export function MetricCompare() {
  const [params, setParams] = useSearchParams();
  const { range } = useTimeRange();
  const hosts = useHostOptions();
  const selection = useMemo(() => parseSelection(params.getAll('s')), [params]);
  const reads = useCompareData(selection, range);

  const setValues = (values: string[]) => {
    const next = new URLSearchParams(params);
    next.delete('s');
    for (const v of values) next.append('s', v);
    setParams(next, { replace: true });
  };

  const hostName = (id: number) => hosts.data?.find((h) => h.id === id)?.label ?? `host-${id}`;

  const entries = selection.map((s, i) => {
    const read = reads[i];
    const data = read?.data;
    let points: { time: string; value: number }[] = [];
    let ifName: string | undefined;
    if (data) {
      if (s.kind === 'metric') {
        points = metricPoints((data as { data?: Parameters<typeof metricPoints>[0] }).data ?? []);
      } else {
        const rows = (data as { data?: InterfaceRow[] }).data;
        points = interfacePoints(s, rows, readTime);
        ifName = interfaceName(s.ifIndex, rows);
      }
    }
    return { s, read, hostId: s.hostId, unit: seriesUnit(s), series: { name: seriesLabel(s, hostName(s.hostId), ifName), data: points } };
  });
  const units = entries.map((e) => e.unit);
  const canShare = canShareAxes(units);
  const shareAxes = canShare && params.get('axes') === '2';
  const charts = compareCharts(entries, shareAxes);
  // One time window for every chart, so a timestamp sits at the same place on each.
  const timeWindow = sharedTimeWindow(charts, chartTime);
  const markSets = useCompareMarks([...new Set(selection.map((s) => s.hostId))], range);
  const setShareAxes = (on: boolean) => {
    const next = new URLSearchParams(params);
    if (on) next.set('axes', '2');
    else next.delete('axes');
    setParams(next, { replace: true });
  };
  const failed = entries.filter((e) => e.read?.isError);

  return (
    <div className="stack">
      <PageHeader title="Compare metrics" />
      <PageHelp
        pageKey="metric-compare"
        title="Compare metrics"
        text="Add the metrics of several devices and interfaces to see them on one timeline. Series measured in different units get their own chart, or share one with a second axis. Pointing at one chart marks the same time on the others. Dashed lines mark the alerts, configuration changes and deployments of those devices. The selection is in the address, so a copied link shows the same lines."
      />
      <AddSeries
        hosts={hosts.data ?? []}
        range={range}
        full={selection.length >= MAX_COMPARE_SERIES}
        onAdd={(s) => setValues(withSeries(params.getAll('s'), s))}
      />
      {selection.length > 0 && (
        <ul className="chip-list" aria-label="Series on the chart" style={{ listStyle: 'none', padding: 0, display: 'flex', flexWrap: 'wrap', gap: 'var(--space-2)' }}>
          {entries.map((e) => (
            <li key={seriesKey(e.s)}>
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                aria-label={`Remove ${e.series.name}`}
                title="Remove from the chart"
                onClick={() => setValues(withoutSeries(params.getAll('s'), e.s))}
              >
                {e.series.name} ×
              </button>
            </li>
          ))}
        </ul>
      )}
      {canShare && (
        <label className="form-check" style={{ display: 'inline-flex', gap: 'var(--space-2)', alignItems: 'center' }}>
          <input type="checkbox" checked={shareAxes} onChange={(e) => setShareAxes(e.target.checked)} />
          Draw both units on one chart with a second axis
        </label>
      )}
      {failed.map((e) => (
        <QueryError key={seriesKey(e.s)} what={e.series.name} query={e.read!} />
      ))}
      {selection.length === 0 ? (
        <EmptyState message="No metrics chosen" description="Pick a device and a metric above and choose Add to draw it." compact />
      ) : (
        charts.map((c) => (
          <section key={`${c.unit}|${c.secondUnit ?? ''}`} aria-label={`Chart in ${[c.unit, c.secondUnit].filter((u) => u != null).map((u) => u!.trim() || 'values').join(' and ')}`}>
            <TimeSeriesChart
              series={c.series}
              secondAxis={c.secondUnit != null ? { name: c.secondUnit.trim(), unit: c.secondUnit.trim() === 'bps' ? 'bps' : c.secondUnit } : undefined}
              annotations={compareMarks(c, markSets, hostName)}
              syncGroup={COMPARE_CURSOR_GROUP}
              timeWindow={timeWindow}
              unit={c.unit === 'bps' ? undefined : c.unit}
              yAxisName={c.unit === 'bps' ? 'bps' : c.unit.trim()}
              downloadName={`compare-${[c.unit, c.secondUnit].filter((u) => u != null).map((u) => u!.trim() || 'values').join('-and-')}`}
            />
          </section>
        ))
      )}
    </div>
  );
}

interface HostChoice {
  id: number;
  label: string;
}

function AddSeries({
  hosts,
  range,
  full,
  onAdd,
}: {
  hosts: readonly HostChoice[];
  range: string;
  full: boolean;
  onAdd: (s: CompareSeries) => void;
}) {
  const [hostId, setHostId] = useState<number | null>(null);
  const [what, setWhat] = useState('metric:cpu_percent');
  const interfaces = useInterfaceTimeSeries(hostId, range, hostId != null);
  const ifRows = (interfaces.data?.data ?? []) as InterfaceRow[];
  const ifChoices = [...new Map(ifRows.map((r) => [r.if_index, r.if_name || `if ${r.if_index}`])).entries()];

  const add = () => {
    if (hostId == null) return;
    const [kind, a, b] = what.split(':');
    if (kind === 'metric') onAdd({ kind: 'metric', hostId, metric: a });
    else onAdd({ kind: 'interface', hostId, ifIndex: Number(a), field: b as InterfaceField });
  };

  return (
    <div className="filter-bar" style={{ display: 'flex', gap: 'var(--space-2)', flexWrap: 'wrap', alignItems: 'end' }}>
      <div className="form-group">
        <label className="form-label" htmlFor="compare-host">Device</label>
        <select
          id="compare-host"
          className="form-select form-select-sm"
          value={hostId ?? ''}
          onChange={(e) => {
            setHostId(e.target.value ? Number(e.target.value) : null);
            setWhat('metric:cpu_percent');
          }}
        >
          <option value="">Choose a device</option>
          {hosts.map((h) => (
            <option key={h.id} value={h.id}>{h.label}</option>
          ))}
        </select>
      </div>
      <div className="form-group">
        <label className="form-label" htmlFor="compare-metric">Metric</label>
        <select id="compare-metric" className="form-select form-select-sm" value={what} onChange={(e) => setWhat(e.target.value)} disabled={hostId == null}>
          <optgroup label="Device">
            {COMPARE_METRICS.map((m) => (
              <option key={m.metric} value={`metric:${m.metric}`}>{m.label}</option>
            ))}
          </optgroup>
          {ifChoices.length > 0 && (
            <optgroup label="Interface">
              {ifChoices.flatMap(([idx, name]) =>
                INTERFACE_FIELDS.map((f) => (
                  <option key={`${idx}:${f.field}`} value={`if:${idx}:${f.field}`}>{`${name} ${f.label.toLowerCase()}`}</option>
                )),
              )}
            </optgroup>
          )}
        </select>
      </div>
      <button type="button" className="btn btn-sm btn-primary" disabled={hostId == null || full} title={full ? `At most ${MAX_COMPARE_SERIES} series` : undefined} onClick={add}>
        Add to chart
      </button>
    </div>
  );
}
