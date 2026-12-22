import { isNotAvailable } from '@/api/client';
import { useMonitoringPollHistory } from '@/api/monitoring';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';

/** How many of the newest polls the table lists. */
const POLL_HISTORY_ROWS = 50;

// The device page's poll history (Overview, `#poll-history`): the newest
// polls with what each read. It was the History modal of Monitoring >
// Devices before MC-06.
export function PollHistory({ hostId }: { hostId: number }) {
  const history = useMonitoringPollHistory(hostId, POLL_HISTORY_ROWS);
  return (
    <section id="poll-history" aria-label="Poll history" className="stack stack-sm">
      <h3 style={{ margin: 0 }}>Poll history</h3>
      {history.error && !history.data && isNotAvailable(history.error) ? (
        // A device outside the user's groups: said as the health header says it (seen in MC-19).
        <EmptyState compact message="Poll history not available: this device is not in your groups or monitoring is not open to you." />
      ) : history.error && !history.data ? (
        <QueryError what="poll history" query={history} />
      ) : history.isPending ? (
        <LoadingState />
      ) : !history.data || history.data.length === 0 ? (
        <EmptyState compact message="Not polled yet." />
      ) : (
        <DataTable aria-label="Poll history" compact stickyHeader maxHeight={400}>
            <thead>
              <tr>
                <th>Time</th>
                <th style={{ textAlign: 'right' }}>CPU</th>
                <th style={{ textAlign: 'right' }}>Memory</th>
                <th style={{ textAlign: 'center' }}>IF Up/Down</th>
                <th style={{ textAlign: 'center' }}>VPN Up/Down</th>
                <th style={{ textAlign: 'right' }}>Routes</th>
                <th style={{ textAlign: 'center' }}>Status</th>
              </tr>
            </thead>
            <tbody>
              {history.data.map((p, idx) => (
                <tr key={p.polled_at ?? idx}>
                  <td>{formatBackendDateTime(p.polled_at)}</td>
                  <td style={{ textAlign: 'right' }}>{p.cpu_percent != null ? `${p.cpu_percent}%` : '-'}</td>
                  <td style={{ textAlign: 'right' }}>{p.memory_percent != null ? `${p.memory_percent}%` : '-'}</td>
                  <td style={{ textAlign: 'center' }}>{p.if_up_count}/{p.if_down_count}</td>
                  <td style={{ textAlign: 'center' }}>{p.vpn_tunnels_up}/{p.vpn_tunnels_down}</td>
                  <td style={{ textAlign: 'right' }}>{p.route_count}</td>
                  {/* An answered poll can carry a note (an interface table cut short): "partial". */}
                  <td
                    style={{
                      textAlign: 'center',
                      color:
                        p.poll_status === 'error' ? 'var(--danger)' : p.poll_error ? 'var(--warning)' : 'var(--success)',
                    }}
                    title={p.poll_error || undefined}
                  >
                    {p.poll_status === 'error' ? 'error' : p.poll_error ? 'partial' : 'ok'}
                  </td>
                </tr>
              ))}
            </tbody>
        </DataTable>
      )}
    </section>
  );
}
