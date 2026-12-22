import { Link } from 'react-router';

import { type ReceiverCounters, useSystemHealth } from '@/api/systemHealth';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { alertDetailLink } from '@/lib/healthReason';

import { SectionCard } from './SectionCard';
import { LOOP_TASK_LABELS, QUEUE_KIND_LABELS, formatSeconds, pollLoopSummary, receiverDropped } from './systemHealth';

const RECEIVERS: { key: 'syslog' | 'trap' | 'flow'; label: string; backlog: (c: ReceiverCounters) => number }[] = [
  { key: 'syslog', label: 'Syslog', backlog: () => 0 },
  { key: 'trap', label: 'SNMP traps', backlog: (c) => Number(c.decode_backlog ?? 0) },
  { key: 'flow', label: 'Flows', backlog: (c) => Number(c.decode_queue ?? 0) + Number(c.buffered_records ?? 0) },
];

/** Plexus's own poller: sweeps, background loops, receivers and queues. */
export function SystemHealthSection() {
  const query = useSystemHealth();
  const data = query.data;
  const loop = data?.poll_loop;
  return (
    <SectionCard
      title="System health"
      description="Whether Plexus itself keeps up: its monitoring sweeps, background jobs, receivers and delivery queues."
    >
      <div className="stack stack-sm" role="group" aria-label="System health">
        {query.isError && <QueryError what="system health" query={query} />}
        {!data && !query.isError && <LoadingState />}
        {loop && loop.behind && (
          <Callout
            tone="danger"
            title="The poll loop is behind"
            action={loop.alert_id != null ? <Link to={alertDetailLink(loop.alert_id)}>Open the alert</Link> : undefined}
          >
            No monitoring sweep finished in {loop.behind_after_intervals} poll intervals. Devices are not polled on time.
          </Callout>
        )}
        {loop && <p>{pollLoopSummary(loop)}</p>}

        {data && (
          <div>
            <h4>Recent sweeps</h4>
            {data.sweeps.length === 0 ? (
              <EmptyState compact message="No sweep stored yet." />
            ) : (
              <DataTable compact aria-label="Recent monitoring sweeps">
                <thead>
                  <tr>
                    <th>Finished</th>
                    <th>Kind</th>
                    <th>Took</th>
                    <th>Devices</th>
                    <th>Due</th>
                    <th>Polled</th>
                    <th>Failed</th>
                    <th>Backed off</th>
                    <th>Late</th>
                    <th>Remote</th>
                  </tr>
                </thead>
                <tbody>
                  {data.sweeps.map((s) => (
                    <tr key={s.id}>
                      <td>{formatBackendDateTime(s.finished_at)}</td>
                      <td>{s.manual ? 'Manual' : 'Scheduled'}</td>
                      <td>{formatSeconds(s.duration_seconds)}</td>
                      <td>{s.targets}</td>
                      <td>{s.due}</td>
                      <td>{s.polled}</td>
                      <td>{s.failed > 0 ? <Badge tone="warning" size="sm">{s.failed}</Badge> : 0}</td>
                      <td>{s.backed_off}</td>
                      <td>{s.late > 0 ? <Badge tone="warning" size="sm">{s.late}</Badge> : 0}</td>
                      <td>{s.remote}</td>
                    </tr>
                  ))}
                </tbody>
              </DataTable>
            )}
          </div>
        )}

        {data && (
          <div>
            <h4>Background jobs</h4>
            <DataTable compact aria-label="Background jobs">
              <thead>
                <tr>
                  <th>Job</th>
                  <th>State</th>
                  <th>Last pass</th>
                  <th>Took</th>
                  <th>Last failure</th>
                  <th>Passes</th>
                </tr>
              </thead>
              <tbody>
                {data.loops.map((l) => {
                  const task = LOOP_TASK_LABELS[l.task] ?? LOOP_TASK_LABELS.unknown;
                  return (
                    <tr key={l.name}>
                      <td><code>{l.name}</code></td>
                      <td>
                        <Badge tone={task.tone} size="sm" title={l.died_with || undefined}>{task.label}</Badge>
                        {l.died_with && <span className="text-muted"> {l.died_with}</span>}
                      </td>
                      <td>{l.reports_passes ? formatBackendDateTime(l.last_finished_at) : <span className="text-muted">Not reported</span>}</td>
                      <td>{formatSeconds(l.last_duration_seconds)}</td>
                      <td>{l.last_failed_at ? `${formatBackendDateTime(l.last_failed_at)} (${l.last_error})` : '-'}</td>
                      <td>{l.reports_passes ? `${l.passes} ok, ${l.failures} failed` : '-'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </DataTable>
          </div>
        )}

        {data && (
          <div>
            <h4>Receivers</h4>
            <p className="form-help">Counted since Plexus started.</p>
            <DataTable compact aria-label="Receivers">
              <thead>
                <tr>
                  <th>Receiver</th>
                  <th>Listening</th>
                  <th>Received</th>
                  <th>Dropped</th>
                  <th>Waiting</th>
                </tr>
              </thead>
              <tbody>
                {RECEIVERS.map((r) => {
                  const c = data.receivers[r.key] ?? {};
                  return (
                    <tr key={r.key}>
                      <td>{r.label}</td>
                      <td>{c.running ? 'Yes' : 'No'}</td>
                      <td>{typeof c.received === 'number' ? c.received : '-'}</td>
                      <td>{receiverDropped(c)}</td>
                      <td>{r.backlog(c)}</td>
                    </tr>
                  );
                })}
                <tr>
                  <td>Syslog and trap events to store</td>
                  <td>-</td>
                  <td>-</td>
                  <td>{receiverDropped(data.receivers.events)}</td>
                  <td>{Number(data.receivers.events?.pending ?? 0)}</td>
                </tr>
              </tbody>
            </DataTable>
          </div>
        )}

        {data && (
          <div>
            <h4>Delivery queues</h4>
            {data.queues.length === 0 ? (
              <EmptyState compact message="No notification channel, SIEM sink or event webhook is running." />
            ) : (
              <DataTable compact aria-label="Delivery queues">
                <thead>
                  <tr>
                    <th>Queue</th>
                    <th>Kind</th>
                    <th>Waiting</th>
                    <th>Dropped (queue full)</th>
                  </tr>
                </thead>
                <tbody>
                  {data.queues.map((q) => (
                    <tr key={`${q.kind}:${q.id}`}>
                      <td>{q.name}</td>
                      <td>{QUEUE_KIND_LABELS[q.kind] ?? q.kind}</td>
                      <td>{q.depth} of {q.size}</td>
                      <td>{q.dropped_queue_full}</td>
                    </tr>
                  ))}
                </tbody>
              </DataTable>
            )}
          </div>
        )}
      </div>
    </SectionCard>
  );
}
