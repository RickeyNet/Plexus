import { Link } from 'react-router';

import {
  InterfaceErrorEvent,
  useAcknowledgeErrorEvent,
  useInterfaceErrorEvents,
  useInterfaceErrorSummary,
  useResolveErrorEvent,
} from '@/api/deviceDetail';
import { useHostQos } from '@/api/qos';
import { SeverityBadge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { TIME_RANGE_PRESETS, type TimeRange } from '@/lib/timeRange-context';
import { clampPreset, toDays } from '@/lib/timeRangeMap';

import { ErrorChart } from './ErrorChart';
import { ERROR_METRIC_LABELS, ERROR_METRICS, type ErrorMetric, errorsQosRows } from './interfaceParts';

// The interface errors of the device page, once the Interface Errors tab:
// the device's open error events and its interfaces with errors or a QoS
// policy (ErrorsQosSummary, on the Interfaces tab), and one interface's
// counts, chart and events (InterfaceErrors, in its detail).

const rangeText = (days: number) => (days === 1 ? '24h' : `${days}d`);

function CountCell({ value }: { value: number | null | undefined }) {
  if (value == null) return <span className="text-muted">0</span>;
  const color = value > 100 ? 'var(--danger)' : value > 0 ? 'var(--warning)' : 'var(--text-light)';
  return <span style={{ color, fontWeight: value > 0 ? 600 : 400 }}>{value.toLocaleString()}</span>;
}

/**
 * The device's open interface error events (Ack, Resolve) and one row per
 * interface with errors or discards in the range, or a QoS policy; a name
 * opens that interface's detail (`linkFor`).
 */
export function ErrorsQosSummary({
  hostId,
  range,
  linkFor,
}: {
  hostId: number;
  range: TimeRange;
  linkFor: (name: string) => string;
}) {
  const days = toDays(clampPreset(range, TIME_RANGE_PRESETS));
  const summary = useInterfaceErrorSummary(hostId, days);
  const events = useInterfaceErrorEvents(hostId);
  const qos = useHostQos(hostId);
  const ack = useAcknowledgeErrorEvent();
  const resolve = useResolveErrorEvent();

  const active = (events.data ?? []).filter((e) => !e.resolved_at);
  const rows = errorsQosRows(summary.data?.interfaces ?? [], qos.data?.classes ?? []);
  const loading = summary.isLoading || events.isLoading || qos.isLoading;

  return (
    <section id="errors-qos" className="card-inset stack stack-sm" style={{ minWidth: 0 }} aria-label="Errors and QoS by interface">
      <h4 style={{ margin: 0, fontSize: '0.95rem' }}>Errors and QoS by interface (last {rangeText(days)})</h4>
      {summary.isError && !summary.data && <QueryError what="the interface error counts" query={summary} />}
      {events.isError && !events.data && <QueryError what="the interface error events" query={events} />}
      {qos.isError && !qos.data && <QueryError what="the QoS statistics of this device" query={qos} />}
      {active.length > 0 && (
        <div style={{ borderLeft: '3px solid var(--danger)', paddingLeft: 'var(--space-2)' }}>
          <div style={{ fontWeight: 600, color: 'var(--danger)', marginBottom: 'var(--space-1)' }}>
            {active.length} Active Error Event{active.length > 1 ? 's' : ''}
          </div>
          <ErrorEventsTable
            events={active}
            linkFor={linkFor}
            onAck={(id) => ack.mutate(id)}
            onResolve={(id) => resolve.mutate(id)}
          />
        </div>
      )}
      {loading && !rows.length ? (
        <LoadingState text="Loading interface errors and QoS…" />
      ) : rows.length === 0 ? (
        <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>
          No interface had errors or discards in this range, and no QoS policy was read. Error counters are
          collected during SNMP polls from the second poll on.
        </p>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <DataTable compact aria-label="Errors and QoS by interface">
            <thead>
              <tr>
                <th>Interface</th>
                {ERROR_METRICS.map((m) => (
                  <th key={m}>{ERROR_METRIC_LABELS[m]}</th>
                ))}
                <th>QoS policy</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.ifIndex}>
                  <td>
                    <Link to={linkFor(r.name)}>
                      <strong>{r.name}</strong>
                    </Link>
                  </td>
                  {ERROR_METRICS.map((m) => (
                    <td key={m}>
                      <CountCell value={r.counts[m]} />
                    </td>
                  ))}
                  <td>
                    {r.policies.join(', ') || <span className="text-muted">-</span>}
                    {r.alertingClasses > 0 && (
                      <span className="badge badge-danger" style={{ marginLeft: 'var(--space-2)' }}>
                        {r.alertingClasses} dropping
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        </div>
      )}
    </section>
  );
}

/** One interface's error counts in the range, its error chart and its error events. */
export function InterfaceErrors({ hostId, range, ifIndex, ifName }: { hostId: number; range: TimeRange; ifIndex: number; ifName?: string }) {
  const days = toDays(clampPreset(range, TIME_RANGE_PRESETS));
  const summary = useInterfaceErrorSummary(hostId, days);
  const events = useInterfaceErrorEvents(hostId);
  const ack = useAcknowledgeErrorEvent();
  const resolve = useResolveErrorEvent();

  if (summary.isLoading || events.isLoading) return <LoadingState text="Loading interface errors…" />;
  const entry = summary.data?.interfaces?.find((i) => i.if_index === ifIndex);
  const mine = (events.data ?? []).filter((e) => e.if_index === ifIndex);
  const active = mine.filter((e) => !e.resolved_at);
  const resolved = mine.filter((e) => e.resolved_at);

  return (
    <div className="stack stack-sm">
      {summary.isError && !summary.data && <QueryError what="the interface error counts" query={summary} />}
      {events.isError && !events.data && <QueryError what="the interface error events" query={events} />}
      <div style={{ display: 'flex', gap: 'var(--space-4)', flexWrap: 'wrap', fontSize: '0.85rem' }}>
        {ERROR_METRICS.map((m: ErrorMetric) => (
          <span key={m}>
            {ERROR_METRIC_LABELS[m]} (last {rangeText(days)}): <CountCell value={entry?.metrics?.[m]?.max_value} />
          </span>
        ))}
      </div>
      <ErrorChart hostId={hostId} ifIndex={ifIndex} ifName={ifName} />
      {active.length > 0 && (
        <>
          <div style={{ fontWeight: 600, color: 'var(--danger)' }}>Active error events</div>
          <ErrorEventsTable events={active} onAck={(id) => ack.mutate(id)} onResolve={(id) => resolve.mutate(id)} />
        </>
      )}
      {resolved.length > 0 && (
        <>
          <div style={{ fontWeight: 600 }}>Recent error events</div>
          <ErrorEventsTable events={resolved.slice(0, 20)} />
        </>
      )}
      {!mine.length && !entry && <EmptyState compact message="No error data for this interface yet" />}
    </div>
  );
}

/**
 * Error events: open ones with Ack and Resolve (when `onAck` is given),
 * resolved ones with their category. With `linkFor` an interface name opens
 * its detail.
 */
function ErrorEventsTable({
  events,
  linkFor,
  onAck,
  onResolve,
}: {
  events: InterfaceErrorEvent[];
  linkFor?: (name: string) => string;
  onAck?: (id: number) => void;
  onResolve?: (id: number) => void;
}) {
  const open = onAck != null;
  return (
    <div style={{ overflowX: 'auto' }}>
      <DataTable compact aria-label={open ? 'Active error events' : 'Recent error events'}>
        <thead>
          <tr>
            <th>Time</th>
            <th>Interface</th>
            <th>Metric</th>
            {open ? <th>Rate</th> : <th>Category</th>}
            {open && <th>Severity</th>}
            <th>{open ? 'Root Cause' : 'Hint'}</th>
            <th>{open ? 'Actions' : 'Status'}</th>
          </tr>
        </thead>
        <tbody>
          {events.map((e) => {
            const name = e.if_name || `idx-${e.if_index}`;
            return (
              <tr key={e.id}>
                <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(e.created_at)}</td>
                <td>
                  {linkFor && e.if_name ? (
                    <Link to={linkFor(e.if_name)}>
                      <strong>{name}</strong>
                    </Link>
                  ) : (
                    <strong>{name}</strong>
                  )}
                </td>
                <td>{e.metric_name}</td>
                {open ? (
                  <td>
                    {e.current_rate != null ? `${e.current_rate.toFixed(2)}/s` : '-'}{' '}
                    <span className="text-muted">
                      ({e.spike_factor != null ? e.spike_factor.toFixed(1) : '?'}× baseline)
                    </span>
                  </td>
                ) : (
                  <td>
                    <span className="badge badge-secondary">{e.root_cause_category || 'unknown'}</span>
                  </td>
                )}
                {open && (
                  <td>
                    <SeverityBadge severity={e.severity} />
                  </td>
                )}
                <td style={{ maxWidth: 300 }}>
                  {open ? e.root_cause_hint || e.root_cause_category || 'unknown' : e.root_cause_hint || ''}
                </td>
                <td>
                  {open ? (
                    <>
                      <button type="button" className="btn btn-xs btn-secondary" onClick={() => onAck?.(e.id)}>
                        {e.acknowledged ? 'Acked' : 'Ack'}
                      </button>{' '}
                      <button type="button" className="btn btn-xs btn-secondary" onClick={() => onResolve?.(e.id)}>
                        Resolve
                      </button>
                    </>
                  ) : (
                    'Resolved'
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </DataTable>
    </div>
  );
}
