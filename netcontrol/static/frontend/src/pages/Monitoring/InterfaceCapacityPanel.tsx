import { useId } from 'react';
import { Link, useNavigate } from 'react-router';

import { useInterfaceCapacity } from '@/api/monitoring';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatChartNumber } from '@/lib/chartFormat';
import { formatKbps } from '@/lib/circuits';
import { clickableProps } from '@/lib/clickable';
import { devicePath } from '@/lib/devicePath';
import { useParamFilter, useParamText } from '@/lib/useLinkedParam';

import {
  CAPACITY_RANGES,
  INTERFACE_CAPACITY_STATS,
  INTERFACE_DEFAULT_THRESHOLD,
  formatInterfaceTrend,
  interfaceCapacityReason,
  parseInterfaceStat,
  parseThreshold,
} from './capacity';

const LIMIT = 50;

/**
 * Interface capacity estimates (Monitoring > Capacity): a straight line
 * through each interface's daily utilization over the toolbar's history and
 * group, and the interfaces heading for the utilization threshold, soonest
 * first. Statistic (`?if_stat=`) and threshold (`?if_threshold=`) are its own
 * and live in the URL; a row opens the interface's detail on its device page.
 */
export function InterfaceCapacityPanel({ range, groupId }: { range: string; groupId: number | null }) {
  const fid = useId();
  const navigate = useNavigate();
  const [statParam, setStat] = useParamFilter('if_stat', parseInterfaceStat);
  const [thresholdText, setThresholdText] = useParamText('if_threshold', 12);
  const stat = statParam ?? 'p95';
  const typed = parseThreshold(thresholdText);
  // Blank or out of range: the preset, so the panel always has a threshold.
  const threshold = typed != null && typed > 0 && typed <= 1000 ? typed : INTERFACE_DEFAULT_THRESHOLD;
  const query = useInterfaceCapacity({ range, group: groupId, threshold, stat, limit: LIMIT });
  const data = query.data;

  return (
    <section className="card stack stack-sm" aria-label="Interface capacity estimates">
      <h3>Interface Utilization Estimates</h3>
      <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
        A straight line through each interface&apos;s daily utilization over the last{' '}
        {CAPACITY_RANGES[range] ?? range}, and the interfaces it takes to the threshold, soonest first. Interfaces
        with no speed or bandwidth set have no utilization and are not estimated. Select an interface for its detail
        on the device page.
      </div>
      <div className="toolbar">
        <label className="text-muted" htmlFor={`${fid}-stat`}>Daily value:</label>
        <select id={`${fid}-stat`} className="form-select" value={stat} onChange={(e) => setStat(e.target.value)}>
          {Object.entries(INTERFACE_CAPACITY_STATS).map(([k, label]) => (
            <option key={k} value={k}>{label}</option>
          ))}
        </select>
        <label className="text-muted" htmlFor={`${fid}-threshold`}>Threshold (%):</label>
        <input
          id={`${fid}-threshold`}
          className="form-input"
          type="number"
          step="any"
          min={1}
          style={{ width: '7rem' }}
          value={thresholdText}
          placeholder={String(INTERFACE_DEFAULT_THRESHOLD)}
          title={`Utilization to estimate a time-to-reach for (blank: ${INTERFACE_DEFAULT_THRESHOLD}%)`}
          onChange={(e) => setThresholdText(e.target.value)}
        />
      </div>
      {query.error && !data ? (
        <QueryError what="the interface capacity estimates" query={query} />
      ) : query.isPending || !data ? (
        <LoadingState />
      ) : data.fitted === 0 ? (
        <EmptyState
          compact
          message="No interface history to estimate from yet."
          description="Estimates need two days or more of daily interface utilization; they appear after the polls have run for two days."
        />
      ) : data.interfaces.length === 0 ? (
        <EmptyState compact message={`No interface is trending toward ${formatChartNumber(threshold)}%.`} />
      ) : (
        <>
          <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>
            {data.count} of {data.fitted} interface{data.fitted === 1 ? '' : 's'} heading for {formatChartNumber(threshold)}%
            {data.truncated ? `; the ${data.limit} soonest shown` : ''}.
          </div>
          <DataTable compact aria-label="Interface capacity estimates">
            <thead>
              <tr>
                <th>Device</th>
                <th>Interface</th>
                <th style={{ textAlign: 'right' }}>Now</th>
                <th style={{ textAlign: 'right' }}>Trend</th>
                <th style={{ textAlign: 'right' }}>Days Until</th>
                <th>Est. Date</th>
              </tr>
            </thead>
            <tbody>
              {data.interfaces.map((e) => {
                const detail = devicePath(e.host_id, 'interfaces', { if: e.if_name });
                const color = e.reached || (e.days_until != null && e.days_until <= 30)
                  ? 'danger'
                  : e.days_until != null && e.days_until <= 90
                    ? 'warning'
                    : e.days_until == null
                      ? 'text-muted'
                      : 'success';
                const speed = e.if_speed_mbps ? formatKbps(e.if_speed_mbps * 1000) : '';
                return (
                  <tr
                    key={`${e.host_id}-${e.if_index}`}
                    className="row-clickable"
                    {...clickableProps(() => void navigate(detail), { role: null })}
                  >
                    <td onClick={(ev) => ev.stopPropagation()}>
                      <DeviceLink hostId={e.host_id} name={e.hostname} />
                    </td>
                    <td>
                      <Link to={detail} onClick={(ev) => ev.stopPropagation()}>{e.if_name}</Link>
                      {speed && <span className="text-muted"> {speed}</span>}
                      <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>
                        {interfaceCapacityReason(e, threshold, stat, range)}
                      </div>
                    </td>
                    <td style={{ textAlign: 'right' }}>{formatChartNumber(e.current_value)}%</td>
                    <td style={{ textAlign: 'right' }}>{formatInterfaceTrend(e.slope_per_day)}</td>
                    <td style={{ textAlign: 'right', color: `var(--${color})`, fontWeight: 600 }}>
                      {e.reached ? 'Reached' : e.days_until != null ? `${e.days_until} days` : 'Over 100 years'}
                    </td>
                    <td>{e.date ?? '-'}</td>
                  </tr>
                );
              })}
            </tbody>
          </DataTable>
        </>
      )}
    </section>
  );
}
