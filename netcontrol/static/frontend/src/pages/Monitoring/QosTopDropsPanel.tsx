import { Link } from 'react-router';

import { useQosTopDrops } from '@/api/qos';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { classBadge, pctText, rateText } from '@/pages/DeviceDetail/qos';

/**
 * The QoS classes dropping the most at their device's last read, across the
 * devices the user may read (Monitoring > Capacity).
 */
export function QosTopDropsPanel() {
  const top = useQosTopDrops(20);
  return (
    <section className="card stack stack-sm" aria-label="Top dropping QoS classes">
      <h3>Top Dropping QoS Classes</h3>
      <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
        Classes of Cisco IOS / IOS XE service policies with drops at their device&apos;s last QoS read, most bits per
        second first. Drops in class-default under congestion are normal.
      </div>
      {top.isError && !top.data ? (
        <QueryError what="the top dropping QoS classes" query={top} />
      ) : top.isPending ? (
        <LoadingState />
      ) : top.data.classes.length === 0 ? (
        <EmptyState compact message="No QoS class is dropping." />
      ) : (
        <DataTable compact aria-label="Top dropping QoS classes">
          <thead>
            <tr>
              <th>Device</th>
              <th>Interface</th>
              <th>Class</th>
              <th>State</th>
              <th style={{ textAlign: 'right' }}>Dropped</th>
              <th style={{ textAlign: 'right' }}>Drop %</th>
              <th style={{ textAlign: 'right' }}>Offered</th>
            </tr>
          </thead>
          <tbody>
            {top.data.classes.map((c) => {
              const badge = classBadge(c);
              return (
                <tr key={`${c.host_id}-${c.labels}`}>
                  <td>
                    <Link to={`/devices/${c.host_id}`}>{c.hostname || `Host ${c.host_id}`}</Link>
                  </td>
                  <td>
                    {c.interface} <span className="text-muted">{c.direction}</span>
                  </td>
                  <td>
                    {c.parent ? `${c.parent} / ` : ''}
                    {c.policy} / {c.class}
                  </td>
                  <td>
                    <span className={`badge ${badge.tone}`}>{badge.label}</span>
                  </td>
                  <td style={{ textAlign: 'right' }}>{rateText(c.drop_bps)}</td>
                  <td style={{ textAlign: 'right' }}>{pctText(c.drop_pct)}</td>
                  <td style={{ textAlign: 'right' }}>{rateText(c.offered_bps)}</td>
                </tr>
              );
            })}
          </tbody>
        </DataTable>
      )}
    </section>
  );
}
