import { Link, useNavigate } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { useQosTopDrops } from '@/api/qos';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { DeviceLink } from '@/components/DeviceLink';
import { clickableProps } from '@/lib/clickable';
import { devicePath } from '@/lib/devicePath';
import { canUseFeature } from '@/lib/tabGating';
import { flowTalkersPath } from '@/pages/DeviceDetail/flowView';
import { classBadge, pctText, qosDropReason, rateText } from '@/pages/DeviceDetail/qos';

/**
 * The QoS classes dropping the most at their device's last read, across the
 * devices the user may read (Monitoring > Capacity). A row says why it is
 * listed and opens its interface's detail on the device page, where the
 * class's drop history is charted; "Top talkers" opens who is using the
 * interface (the device Flow tab cut to it).
 */
export function QosTopDropsPanel() {
  const top = useQosTopDrops(20);
  const navigate = useNavigate();
  const showFlow = canUseFeature('traffic-analysis', useAuthStatus().data);
  return (
    <section className="card stack stack-sm" aria-label="Top dropping QoS classes">
      <h3>Top Dropping QoS Classes</h3>
      <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
        Classes of Cisco IOS / IOS XE service policies with drops at their device&apos;s last QoS read, most bits per
        second first. Drops in class-default under congestion are normal. Select a class for its interface and drop
        history on the device page{showFlow ? ', or Top talkers for who is using the interface' : ''}.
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
              const ifName = c.if_name || c.interface;
              const detail = devicePath(c.host_id, 'interfaces', { if: ifName });
              return (
                <tr
                  key={`${c.host_id}-${c.labels}`}
                  className="row-clickable"
                  {...clickableProps(() => void navigate(detail), { role: null })}
                >
                  <td onClick={(e) => e.stopPropagation()}>
                    <DeviceLink hostId={c.host_id} name={c.hostname} />
                  </td>
                  <td onClick={(e) => e.stopPropagation()}>
                    <Link to={detail}>{c.interface}</Link> <span className="text-muted">{c.direction}</span>
                    {showFlow && (
                      <div style={{ fontSize: 'var(--text-xs)' }}>
                        <Link to={flowTalkersPath(c.host_id, ifName)} aria-label={`Top talkers on ${c.interface}`}>
                          Top talkers
                        </Link>
                      </div>
                    )}
                  </td>
                  <td>
                    {c.parent ? `${c.parent} / ` : ''}
                    {c.policy} / {c.class}
                    <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>
                      {qosDropReason(c, c.read_at)}
                    </div>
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
