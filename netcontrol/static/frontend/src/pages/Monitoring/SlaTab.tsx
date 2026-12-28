import { useId, useMemo, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router';

import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import {
  useSlaCompliance,
  useSlaComplianceHistory,
  slaExportPath,
  useSlaHostDetail,
  useSlaSummary,
  type SlaComplianceCounts,
  type SlaComplianceRow,
  type SlaDailyPoint,
  type SlaHostSummary,
} from '@/api/monitoring';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime } from '@/lib/datetime';
import { TimeSeriesChart } from '@/lib/echart';
import { useParamFilter, useSetParams } from '@/lib/useLinkedParam';
import {
  AVAILABILITY_DAYS_PARAM,
  AVAILABILITY_HOST_PARAM,
  availabilityHostPath,
  formatMinutes,
  formatUnknownTime,
  formatUptimePct,
  parseAvailabilityDays,
  parseAvailabilityHost,
  slaStatusBadge,
} from './helpers';
import { formatSlaValue, slaMissFromOutages, slaMisses, slaMissLine } from './slaMiss';
import { DeviceLink } from '@/components/DeviceLink';

const stop = (e: { stopPropagation: () => void }) => e.stopPropagation();

/**
 * Monitoring -> Availability & SLA -> SLA (/monitoring/availability/sla):
 * the SLA figures of the polled devices over the period (`?days=`) and how
 * each compares with its targets; a missed target says by how much. A row
 * opens the device's SLA detail (`?host=<id>`: its targets, daily trends
 * and the outages behind a missed uptime target), its name the device page.
 */
export function SlaTab() {
  const fid = useId();
  const [daysParam, setDaysParam] = useParamFilter(AVAILABILITY_DAYS_PARAM, parseAvailabilityDays);
  const days = daysParam ?? 30;
  const summary = useSlaSummary(days);
  const compliance = useSlaCompliance();
  const [hostQuery, setHostQuery] = useState('');
  const [detailHostId] = useParamFilter(AVAILABILITY_HOST_PARAM, parseAvailabilityHost);
  const setParams = useSetParams();
  const location = useLocation();
  const navigate = useNavigate();

  /** Open a device's SLA detail: a history entry, so Back closes it. */
  function openHost(hostId: number) {
    const params = new URLSearchParams(location.search);
    params.set(AVAILABILITY_HOST_PARAM, String(hostId));
    void navigate({ pathname: location.pathname, search: `?${params.toString()}` });
  }

  return (
    <div className="stack stack-sm">
      <div className="toolbar">
        <label className="text-muted" htmlFor={`${fid}-period`}>Period:</label>
        <select id={`${fid}-period`} className="form-select" value={days} onChange={(e) => setDaysParam(e.target.value)}>
          <option value={7}>Last 7 days</option>
          <option value={30}>Last 30 days</option>
          <option value={90}>Last 90 days</option>
          <option value={365}>Last 365 days</option>
          {![7, 30, 90, 365].includes(days) && <option value={days}>Last {days} days</option>}
        </select>
        <a
          className="btn"
          href={slaExportPath(days, hostQuery)}
          download="sla.csv"
          title="Download the devices of this period, narrowed by the search, as a CSV file"
        >
          Export CSV
        </a>
      </div>

      {summary.error && !summary.data ? (
        <QueryError what="SLA summary" query={summary} />
      ) : summary.isPending ? (
        <LoadingState />
      ) : (
        <>
          <SlaComplianceStrip compliance={summary.data.compliance} />

          <SlaGauges summary={summary.data} />
        </>
      )}

      {summary.data && (
        <>
          <input
            className="form-input"
            placeholder="Search devices…"
            aria-label="Search devices"
            value={hostQuery}
            onChange={(e) => setHostQuery(e.target.value)}
          />
          <SlaHostsList
            summary={summary.data}
            compliance={compliance.data ?? []}
            query={hostQuery}
            onSelect={openHost}
          />
          <SlaIncidents summary={summary.data} />
        </>
      )}

      {detailHostId != null && (
        <SlaHostDetailModal
          key={detailHostId}
          hostId={detailHostId}
          days={days}
          onClose={() => setParams({ [AVAILABILITY_HOST_PARAM]: null })}
        />
      )}
    </div>
  );
}

// Hosts per worst SLA target status, as evaluated on the server (hourly, or
// on demand from Configure -> SLA Targets). Target windows are set per target
// and are independent of the Period selector.
function SlaComplianceStrip({ compliance }: { compliance?: SlaComplianceCounts }) {
  if (!compliance || compliance.hosts === 0) {
    return (
      <div className="card card-sm text-muted" style={{ fontSize: '0.9em' }}>
        No SLA target has been evaluated yet. Define targets under Configure, SLA Targets.
      </div>
    );
  }
  const items: { key: 'met' | 'warn' | 'breach' | 'no_data'; color: string }[] = [
    { key: 'met', color: 'var(--success)' },
    { key: 'warn', color: 'var(--warning)' },
    { key: 'breach', color: 'var(--danger)' },
    { key: 'no_data', color: 'var(--text-muted)' },
  ];
  return (
    <div className="card card-sm" style={{ display: 'flex', gap: 'var(--space-5)', flexWrap: 'wrap', alignItems: 'center' }}>
      <strong>SLA compliance</strong>
      {items.map(({ key, color }) => (
        <div key={key}>
          <span className="text-muted">{slaStatusBadge(key).label}:</span>{' '}
          <strong style={{ color }}>{compliance[key]}</strong>
        </div>
      ))}
      <div className="text-muted" style={{ fontSize: '0.85em', marginLeft: 'auto' }}>
        {compliance.hosts} device{compliance.hosts === 1 ? '' : 's'} with targets, evaluated {formatBackendDateTime(compliance.evaluated_at)}
      </div>
    </div>
  );
}

const CIRC = 2 * Math.PI * 52;

function Gauge({ value, label, scale, format }: { value: number | null | undefined; label: string; scale: number; format: (v: number) => string }) {
  const v = value ?? 0;
  const pct = Math.min(v / scale, 1);
  return (
    <div className="card card-sm" style={{ textAlign: 'center', minWidth: 130 }}>
      <svg viewBox="0 0 120 120" width="100" height="100">
        <circle cx="60" cy="60" r="52" fill="none" stroke="var(--bg-secondary)" strokeWidth="10" />
        <circle
          cx="60"
          cy="60"
          r="52"
          fill="none"
          stroke="var(--primary)"
          strokeWidth="10"
          strokeDasharray={`${pct * CIRC} ${CIRC}`}
          strokeDashoffset={CIRC / 4}
          transform="rotate(-90 60 60)"
          strokeLinecap="round"
        />
      </svg>
      <div style={{ fontSize: '1.1em', fontWeight: 600 }}>{value != null ? format(v) : '-'}</div>
      <div className="text-muted" style={{ fontSize: '0.8em' }}>{label}</div>
    </div>
  );
}

function SlaGauges({ summary }: { summary?: { avg_uptime_pct?: number | null; avg_latency_ms?: number | null; avg_jitter_ms?: number | null; avg_packet_loss_pct?: number | null; mttr_minutes?: number | null; mtta_minutes?: number | null; mttd_minutes?: number | null } }) {
  return (
    <div style={{ display: 'flex', gap: 'var(--space-3)', flexWrap: 'wrap', alignItems: 'center' }}>
      <Gauge value={summary?.avg_uptime_pct} label="Avg Uptime" scale={100} format={(v) => `${v.toFixed(2)}%`} />
      <Gauge value={summary?.avg_latency_ms} label="Avg Latency" scale={500} format={(v) => `${v.toFixed(1)}ms`} />
      <Gauge value={summary?.avg_jitter_ms} label="Avg Jitter" scale={100} format={(v) => `${v.toFixed(1)}ms`} />
      <Gauge value={summary?.avg_packet_loss_pct} label="Avg Pkt Loss" scale={100} format={(v) => `${v.toFixed(2)}%`} />
      <div className="card card-sm" style={{ minWidth: 110 }}>
        <div className="text-muted" style={{ fontSize: '0.8em' }}>MTTR</div>
        <div style={{ fontWeight: 600, fontSize: '1.1em' }}>{formatMinutes(summary?.mttr_minutes)}</div>
        <div className="text-muted" style={{ fontSize: '0.8em', marginTop: '0.4rem' }}>MTTA</div>
        <div style={{ fontWeight: 600, fontSize: '1.1em' }}>{formatMinutes(summary?.mtta_minutes)}</div>
        <div className="text-muted" style={{ fontSize: '0.8em', marginTop: '0.4rem' }}>MTTD</div>
        <div style={{ fontWeight: 600, fontSize: '1.1em' }}>{formatMinutes(summary?.mttd_minutes)}</div>
      </div>
    </div>
  );
}

function SlaHostsList({
  summary,
  compliance,
  query,
  onSelect,
}: {
  summary?: { hosts: SlaHostSummary[] };
  /** The latest evaluation of every (target, device): the missed ones say why a row is listed as missed. */
  compliance: readonly SlaComplianceRow[];
  query: string;
  onSelect: (id: number) => void;
}) {
  const hosts = summary?.hosts ?? [];
  const q = query.trim().toLowerCase();
  const filtered = q
    ? hosts.filter((h) => (h.hostname ?? '').toLowerCase().includes(q) || (h.ip_address ?? '').toLowerCase().includes(q))
    : hosts;

  if (filtered.length === 0) {
    return <EmptyState message="No SLA data available - run monitoring polls to collect metrics." />;
  }
  return (
    <DataTable>
      <thead>
        <tr>
          <th>Device</th>
          <th>Uptime</th>
          <th title="Time with no known state, left out of the uptime">Unknown</th>
          <th>Latency</th>
          <th>Jitter</th>
          <th>Pkt Loss</th>
          <th>Status</th>
        </tr>
      </thead>
      <tbody>
      {filtered.map((h) => {
        const uptimeColor =
          h.uptime_pct == null ? 'text-muted' : h.uptime_pct >= 99.9 ? 'success' : h.uptime_pct >= 99 ? 'warning' : 'danger';
        const badge = slaStatusBadge(h.sla_status);
        const miss = slaMisses(compliance.filter((r) => r.host_id === h.host_id))[0];
        return (
          <tr
            key={h.host_id}
            className="row-clickable"
            {...clickableProps(() => onSelect(h.host_id), { role: null })}
          >
            {/* The long miss line under Status would otherwise squeeze this column and split names at a hyphen. */}
            <td style={{ whiteSpace: 'nowrap' }}>
              <strong onClick={stop}>
                <DeviceLink hostId={h.host_id} name={h.hostname} address={h.ip_address} />
              </strong>
              <span className="text-muted" style={{ fontSize: '0.8em', marginLeft: '0.4rem' }}>{h.ip_address}</span>
            </td>
            <td style={{ color: `var(--${uptimeColor})`, fontWeight: 600 }}>{formatUptimePct(h.uptime_pct)}</td>
            <td>{formatUnknownTime(h.unknown_seconds)}</td>
            <td>{h.avg_latency_ms != null ? `${h.avg_latency_ms.toFixed(1)}ms` : '-'}</td>
            <td>{h.jitter_ms != null ? `${h.jitter_ms.toFixed(1)}ms` : '-'}</td>
            <td>{h.avg_packet_loss_pct != null ? `${h.avg_packet_loss_pct.toFixed(2)}%` : '-'}</td>
            <td>
              <span className={badge.cls}>{badge.label}</span>
              {miss && (
                <div className="text-muted" style={{ fontSize: '0.8em' }}>
                  {miss.line}
                </div>
              )}
            </td>
          </tr>
        );
      })}
      </tbody>
    </DataTable>
  );
}

// Alert counts of the period. MTTR, MTTA and MTTD are in the cards above (SlaGauges);
// this card only says what they mean.
function SlaIncidents({ summary }: { summary?: { total_alerts?: number; resolved_alerts?: number } }) {
  const total = summary?.total_alerts ?? 0;
  const resolved = summary?.resolved_alerts ?? 0;
  const open = total - resolved;
  return (
    <div className="card">
      <div style={{ display: 'flex', gap: '2rem', flexWrap: 'wrap', marginBottom: '0.75rem' }}>
        <div><span className="text-muted">Total Alerts:</span> <strong>{total}</strong></div>
        <div><span className="text-muted">Resolved:</span> <strong style={{ color: 'var(--success)' }}>{resolved}</strong></div>
        <div><span className="text-muted">Open:</span> <strong style={{ color: open > 0 ? 'var(--danger)' : 'var(--success)' }}>{open}</strong></div>
      </div>
      <div className="text-muted" style={{ fontSize: '0.85em' }}>
        <p><strong>MTTR</strong> (Mean Time To Repair): time from alert to the condition clearing (or, for an alert nothing clears, to its acknowledgement).</p>
        <p><strong>MTTA</strong> (Mean Time To Acknowledge): time from alert to an operator acknowledging it.</p>
        <p><strong>MTTD</strong> (Mean Time To Detect): time from first failure to alert creation.</p>
      </div>
    </div>
  );
}

type SlaDailyField = Exclude<keyof SlaDailyPoint, 'day'>;

// The four daily SLA series of one host, each with its unit on the axis and in the tooltip.
const SLA_CHARTS: { field: SlaDailyField; label: string; unit: string; color: string; floor: number; ceiling?: number }[] = [
  { field: 'uptime_pct', label: 'Uptime', unit: '%', color: 'var(--success)', floor: 95, ceiling: 100 },
  { field: 'avg_latency_ms', label: 'Latency', unit: ' ms', color: 'var(--primary)', floor: 0 },
  { field: 'jitter_ms', label: 'Jitter', unit: ' ms', color: 'var(--warning)', floor: 0 },
  { field: 'avg_packet_loss_pct', label: 'Packet Loss', unit: '%', color: 'var(--danger)', floor: 0 },
];

function SlaDailyCharts({ daily }: { daily: SlaDailyPoint[] }) {
  return (
    <>
      {SLA_CHARTS.map((c) => (
        <SlaChart key={c.field} daily={daily} {...c} />
      ))}
    </>
  );
}

function SlaChart({
  daily,
  field,
  label,
  unit,
  color,
  floor,
  ceiling,
}: {
  daily: SlaDailyPoint[];
  field: SlaDailyField;
  label: string;
  unit: string;
  color: string;
  /** Lowest y value shown unless the data goes below it. */
  floor: number;
  ceiling?: number;
}) {
  const series = useMemo(() => {
    const data = daily.flatMap((d) => {
      const v = d[field];
      return typeof v === 'number' ? [{ time: d.day, value: v }] : [];
    });
    return [{ name: label, data, color }];
  }, [daily, field, label, color]);
  const values = series[0].data.map((p) => p.value);

  return (
    <div className="card">
      <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>{`Daily ${label} (${unit.trim()})`}</div>
      {values.length === 0 ? (
        <EmptyState compact message="No data" />
      ) : (
        <TimeSeriesChart
          series={series}
          downloadName={`SLA daily ${label}`}
          area
          unit={unit}
          yAxisName={unit.trim()}
          yMin={Math.floor(Math.min(floor, ...values))}
          yMax={ceiling}
          height={200}
        />
      )}
    </div>
  );
}

function SlaHostDetailModal({ hostId, days, onClose }: { hostId: number; days: number; onClose: () => void }) {
  const detail = useSlaHostDetail(hostId, days);
  return (
    <Modal isOpen onClose={onClose} title={`SLA Detail: ${detail.data?.hostname ?? `Device #${hostId}`}`} size="medium">
      {detail.error && !detail.data ? (
        <QueryError what="SLA detail" query={detail} />
      ) : (
        detail.isPending && <LoadingState />
      )}
      {detail.data && (
        <div className="stack">
          <div style={{ display: 'flex', gap: 'var(--space-5)', flexWrap: 'wrap', fontSize: '0.9em' }}>
            <div><span className="text-muted">Device:</span> <strong><DeviceLink hostId={hostId} name={detail.data.hostname} address={detail.data.ip_address} /></strong></div>
            <div><span className="text-muted">IP:</span> {detail.data.ip_address}</div>
            <div><span className="text-muted">Type:</span> {detail.data.device_type ?? '-'}</div>
            <div><span className="text-muted">Period:</span> {detail.data.period_days} days</div>
            <div><span className="text-muted">Alerts:</span> {detail.data.total_alerts} ({detail.data.resolved_alerts} resolved)</div>
            <div><span className="text-muted">MTTR:</span> {formatMinutes(detail.data.mttr_minutes)}</div>
            <div><span className="text-muted">MTTA:</span> {formatMinutes(detail.data.mtta_minutes)}</div>
          </div>
          <SlaHostTargets hostId={hostId} />
          {detail.data.daily && detail.data.daily.length > 0 ? (
            <SlaDailyCharts daily={detail.data.daily} />
          ) : (
            <EmptyState compact message="No daily trend data available." />
          )}
        </div>
      )}
    </Modal>
  );
}

// The host's SLA targets as last evaluated on the server (a missed one says
// by how much, and an uptime target links the outages over its window), and
// the recent status changes.
function SlaHostTargets({ hostId }: { hostId: number }) {
  const compliance = useSlaCompliance(hostId);
  const history = useSlaComplianceHistory(hostId, 10);
  const rows = compliance.data ?? [];
  const changes = history.data ?? [];
  if (compliance.error && !compliance.data) {
    return (
      <QueryError what="SLA targets" query={compliance} />
    );
  }
  if (rows.length === 0 && changes.length === 0) return null;
  return (
    <div className="card card-sm">
      <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>SLA targets</div>
      {rows.length > 0 && (
        <table className="data-table">
          <thead>
            <tr>
              <th>Target</th>
              <th>Value</th>
              <th>Target / Warning</th>
              <th>Window</th>
              <th>Status</th>
              <th>Since</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const badge = slaStatusBadge(r.status);
              const line = slaMissLine(r);
              return (
                <tr key={r.target_id}>
                  <td>{r.target_name}</td>
                  <td>{formatSlaValue(r.metric, r.value)}</td>
                  <td>{formatSlaValue(r.metric, r.target_value)} / {formatSlaValue(r.metric, r.warning_value)}</td>
                  <td>{r.window_days} days</td>
                  <td>
                    <span className={badge.cls}>{badge.label}</span>
                    {line && <div style={{ fontSize: '0.85em' }}>{line}</div>}
                    {line && slaMissFromOutages(r) && (
                      <Link to={availabilityHostPath(hostId, r.window_days)} style={{ fontSize: '0.85em' }}>
                        Outages over the {r.window_days} days
                      </Link>
                    )}
                  </td>
                  <td>{formatBackendDateTime(r.status_since)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {changes.length > 0 && (
        <>
          <div className="text-muted" style={{ fontSize: '0.85em', margin: '0.75rem 0 0.25rem' }}>Recent status changes</div>
          {changes.map((c) => (
            <div key={c.id} style={{ fontSize: '0.85em', display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
              <span className="text-muted">{formatBackendDateTime(c.evaluated_at)}</span>
              <span>{c.target_name}:</span>
              {c.previous_status && <span className={slaStatusBadge(c.previous_status).cls}>{slaStatusBadge(c.previous_status).label}</span>}
              {c.previous_status && <span className="text-muted">to</span>}
              <span className={slaStatusBadge(c.status).cls}>{slaStatusBadge(c.status).label}</span>
              <span className="text-muted">{formatSlaValue(c.metric, c.value)}</span>
            </div>
          ))}
        </>
      )}
    </div>
  );
}
