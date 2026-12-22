import { useId, useMemo } from 'react';
import { Link, useNavigate } from 'react-router';

import { groupLabel } from '@/api/inventory';
import { useInventoryGroups } from '@/api/compliance';
import { useCapacityPlanning } from '@/api/monitoring';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { clickableProps } from '@/lib/clickable';
import { TimeSeriesChart, type TimeSeries } from '@/lib/echart';
import { maxOf } from '@/lib/extent';
import { useParamFilter, useParamText, useSetParams } from '@/lib/useLinkedParam';

import {
  CAPACITY_METRICS,
  CAPACITY_RANGES,
  capacityChartPath,
  capacityReasonLine,
  fleetDailyAverage,
  fleetProjection,
  formatCapacityValue,
  parseCapacityMetric,
  parseThreshold,
  thresholdEstimates,
} from './capacity';
import { DhcpPoolsPanel } from './DhcpPoolsPanel';
import { InterfaceCapacityPanel } from './InterfaceCapacityPanel';
import { QosTopDropsPanel } from './QosTopDropsPanel';

const PROJECTION_DAYS = 90;
// `?threshold=none`: the box was cleared on purpose (no estimate), unlike an
// absent parameter, which takes the metric's preset.
const NO_THRESHOLD = 'none';

const parseRange = (v: string | null) => (v && Object.hasOwn(CAPACITY_RANGES, v) ? v : null);
const parseGroup = (v: string | null) => (v && /^\d{1,9}$/.test(v) ? Number(v) : null);

export function CapacityTab() {
  const groups = useInventoryGroups();
  const fid = useId();
  const navigate = useNavigate();
  // Metric, history, group and threshold live in the URL, so Back from a
  // device's chart returns to the same estimates.
  const setParams = useSetParams();
  const [metricParam] = useParamFilter('metric', parseCapacityMetric);
  const [rangeParam, setRange] = useParamFilter('range', parseRange);
  const [groupId, setGroup] = useParamFilter('group', parseGroup);
  const [thresholdParam, setThresholdParam] = useParamText('threshold', 40);
  const metric = metricParam ?? 'cpu_percent';
  const range = rangeParam ?? '90d';

  const meta = CAPACITY_METRICS[metric];
  // An untouched threshold is the metric's preset (80 for percentages, none
  // for counts); a new metric starts from its own preset.
  const thresholdInput =
    thresholdParam === ''
      ? meta?.defaultThreshold != null
        ? String(meta.defaultThreshold)
        : ''
      : thresholdParam === NO_THRESHOLD
        ? ''
        : thresholdParam;
  const threshold = parseThreshold(thresholdInput);

  const query = useCapacityPlanning({ metric, range, group: groupId, projectionDays: PROJECTION_DAYS, threshold });
  const rows = query.data?.data;
  const perHost = query.data?.per_host;

  const actual = useMemo(() => fleetDailyAverage(rows ?? []), [rows]);
  const projected = useMemo(() => fleetProjection(perHost ?? []), [perHost]);
  const estimates = useMemo(() => thresholdEstimates(perHost ?? []), [perHost]);
  const series: TimeSeries[] = useMemo(
    () => [
      { name: 'Actual', data: actual, color: 'var(--primary)' },
      ...(projected.length ? [{ name: 'Projected', data: projected, color: 'var(--warning)', dashed: true }] : []),
    ],
    [actual, projected],
  );
  const chartThreshold = useMemo(
    () => (threshold != null ? { value: threshold, label: `Threshold ${formatCapacityValue(metric, threshold)}` } : undefined),
    [threshold, metric],
  );
  // Keep the threshold line in view when every value is still below it.
  const peak = maxOf([...actual, ...projected].map((p) => p.value), -Infinity);
  const yMax = threshold != null && threshold >= peak ? Math.ceil(threshold * 1.05) : undefined;
  const hostCount = perHost?.length ?? 0;

  return (
    <div>
      <div className="toolbar">
        <label className="text-muted" htmlFor={`${fid}-metric`}>Metric:</label>
        <select id={`${fid}-metric`} className="form-select" value={metric} onChange={(e) => setParams({ metric: e.target.value, threshold: null })}>
          {Object.entries(CAPACITY_METRICS).map(([k, m]) => (
            <option key={k} value={k}>{m.label}</option>
          ))}
        </select>
        {/* Trend projection needs 30d-365d of history, chosen apart from the global bar. */}
        <label className="text-muted" htmlFor="capacity-history">History:</label>
        <select
          id="capacity-history"
          className="form-select"
          value={range}
          onChange={(e) => setRange(e.target.value)}
          title="History window used to fit the trend (independent of the global time range)"
        >
          {Object.entries(CAPACITY_RANGES).map(([k, label]) => (
            <option key={k} value={k}>{label}</option>
          ))}
        </select>
        <label className="text-muted" htmlFor={`${fid}-group`}>Group:</label>
        <select
          id={`${fid}-group`}
          className="form-select"
          value={groupId ?? ''}
          onChange={(e) => setGroup(e.target.value || null)}
        >
          <option value="">All Groups</option>
          {(groups.data ?? []).map((g) => (
            <option key={g.id} value={g.id}>{groupLabel(g)}</option>
          ))}
        </select>
        <label className="text-muted" htmlFor={`${fid}-threshold`}>Threshold{meta?.unit ? ` (${meta.unit})` : ''}:</label>
        <input
          id={`${fid}-threshold`}
          className="form-input"
          type="number"
          step="any"
          style={{ width: '7rem' }}
          value={thresholdInput}
          placeholder="None"
          title="Value to estimate a time-to-reach for. Leave blank for no estimate."
          onChange={(e) => setThresholdParam(e.target.value === '' ? NO_THRESHOLD : e.target.value)}
        />
      </div>

      {query.error && !query.data ? (
        <QueryError what="capacity data" query={query} />
      ) : (
        query.isPending && <LoadingState />
      )}

      {query.data && actual.length === 0 ? (
        <EmptyState message="No capacity data - run polls to collect metrics." />
      ) : query.data && (
        <div className="stack">
          <div className="card">
            <div style={{ fontWeight: 600 }}>{meta?.label ?? metric}</div>
            <div className="text-muted" style={{ fontSize: '0.85em', marginBottom: '0.5rem' }}>
              Daily average across {hostCount} device{hostCount === 1 ? '' : 's'}, with each device's linear trend
              projected {PROJECTION_DAYS} days ahead.
            </div>
            <TimeSeriesChart
              series={series}
              downloadName={`Capacity ${meta?.label ?? metric}`}
              yAxisName={meta?.unit || undefined}
              unit={meta?.unit}
              yMax={yMax}
              height={300}
              threshold={chartThreshold}
            />
          </div>

          <div className="card">
            <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>
              Threshold Estimates{threshold != null ? `: ${formatCapacityValue(metric, threshold)}` : ''}
            </div>
            {threshold == null ? (
              <EmptyState compact message="No threshold set" description="Enter a threshold above to estimate when each device reaches it." />
            ) : estimates.length === 0 ? (
              <EmptyState compact message="No device is trending toward this threshold." />
            ) : (
              <>
              <div className="text-muted" style={{ fontSize: 'var(--text-sm)', marginBottom: 'var(--space-2)' }}>
                Select a device for its {meta?.label ?? metric} chart on its device page.
              </div>
              <DataTable compact>
                <thead>
                  <tr>
                    <th>Device</th>
                    <th style={{ textAlign: 'right' }}>Current</th>
                    <th style={{ textAlign: 'right' }}>Days Until</th>
                    <th>Est. Date</th>
                  </tr>
                </thead>
                <tbody>
                  {estimates.map((e) => {
                    const color = e.daysUntil == null ? 'text-muted' : e.daysUntil <= 30 ? 'danger' : e.daysUntil <= 90 ? 'warning' : 'success';
                    const chart = e.hostId != null ? capacityChartPath(e.hostId, metric) : null;
                    return (
                      <tr
                        key={e.key}
                        className={chart ? 'row-clickable' : undefined}
                        {...(chart ? clickableProps(() => void navigate(chart), { role: null }) : {})}
                      >
                        <td>
                          <span onClick={(ev) => ev.stopPropagation()}>
                            <DeviceLink hostId={e.hostId} name={e.hostname} />
                          </span>
                          <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>
                            {capacityReasonLine(metric, e, threshold, range)}
                            {chart && (
                              <>
                                {' '}
                                <Link to={chart} onClick={(ev) => ev.stopPropagation()}>
                                  {meta?.label ?? metric} chart of {e.hostname}
                                </Link>
                              </>
                            )}
                          </div>
                        </td>
                        <td style={{ textAlign: 'right' }}>{formatCapacityValue(metric, e.currentValue)}</td>
                        <td style={{ textAlign: 'right', color: `var(--${color})`, fontWeight: 600 }}>
                          {e.daysUntil != null ? `${e.daysUntil} days` : 'Over 100 years'}
                        </td>
                        <td>{e.date ?? '-'}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </DataTable>
              </>
            )}
          </div>
        </div>
      )}

      {/* Interface utilization: the history and group above, its own threshold. */}
      <div className="stack" style={{ marginTop: 'var(--space-4)' }}>
        <InterfaceCapacityPanel range={range} groupId={groupId} />
      </div>

      {/* Address capacity: not filtered by the metric, history or group above. */}
      <div className="stack" style={{ marginTop: 'var(--space-4)' }}>
        <DhcpPoolsPanel />
        <QosTopDropsPanel />
      </div>
    </div>
  );
}
