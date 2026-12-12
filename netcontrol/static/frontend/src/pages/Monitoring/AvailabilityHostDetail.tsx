// The row detail of one device on Monitoring > Availability & SLA > Devices
// (`?host=<id>`, with the page's `?days=`): its outages and state changes
// over the period, the device and its components (interfaces), with links to
// its device page and its SLA detail.

import { Link } from 'react-router';

import { type AvailabilityHost, useAvailabilityOutages, useAvailabilityTransitions } from '@/api/monitoring';
import { StatusBadge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { deviceLabel } from '@/lib/devicePath';
import { useParamFilter, useSetParams } from '@/lib/useLinkedParam';

import {
  AVAILABILITY_HOST_PARAM,
  componentLabel,
  formatUptime,
  formatUptimePct,
  parseAvailabilityHost,
  slaHostPath,
} from './helpers';

// Outages and state changes one detail lists, newest first.
const DETAIL_ROWS = 200;

/** The detail of the device the URL names (`?host=`), or nothing; Close drops the parameter. */
export function AvailabilityHostDetailFromUrl({ lookup, days }: { lookup: readonly AvailabilityHost[]; days: number }) {
  const [hostId] = useParamFilter(AVAILABILITY_HOST_PARAM, parseAvailabilityHost);
  const setParams = useSetParams();
  if (hostId == null) return null;
  return (
    <AvailabilityHostDetail
      key={hostId}
      hostId={hostId}
      host={lookup.find((h) => h.host_id === hostId) ?? null}
      days={days}
      onClose={() => setParams({ [AVAILABILITY_HOST_PARAM]: null })}
    />
  );
}

export function AvailabilityHostDetail({
  hostId,
  host,
  days,
  onClose,
}: {
  hostId: number;
  host: AvailabilityHost | null;
  days: number;
  onClose: () => void;
}) {
  const outages = useAvailabilityOutages({ hostId, days, limit: DETAIL_ROWS });
  const transitions = useAvailabilityTransitions({ hostId, days, limit: DETAIL_ROWS });
  const name = host?.hostname ?? outages.data?.outages[0]?.hostname ?? transitions.data?.transitions[0]?.hostname;
  const label = deviceLabel(hostId, name, host?.ip_address);

  return (
    <Modal isOpen onClose={onClose} title={`Availability: ${label}`} size="large">
      <div className="stack">
        <div style={{ display: 'flex', gap: 'var(--space-4)', flexWrap: 'wrap', alignItems: 'center' }}>
          {host?.current_state && <StatusBadge status={host.current_state} />}
          {host && (
            <span>
              <span className="text-muted">Uptime ({days}d):</span> {formatUptimePct(host.uptime_pct)}
            </span>
          )}
          <DeviceLink hostId={hostId} name={name} address={host?.ip_address} title={`Open the device page of ${label}`}>
            Device page
          </DeviceLink>
          <Link to={slaHostPath(hostId)}>SLA detail</Link>
        </div>

        <section aria-label="Outages">
          <h4>Outages ({days}d)</h4>
          {outages.error && !outages.data ? (
            <QueryError what="outages" query={outages} />
          ) : outages.isPending ? (
            <LoadingState />
          ) : !outages.data?.outages.length ? (
            <EmptyState compact message={`No outages in the last ${days} days.`} />
          ) : (
            <DataTable>
              <thead>
                <tr>
                  <th>Component</th>
                  <th>Started</th>
                  <th>Ended</th>
                  <th style={{ textAlign: 'right' }}>Duration</th>
                </tr>
              </thead>
              <tbody>
                {outages.data.outages.map((o) => (
                  <tr key={o.id}>
                    <td>{componentLabel(o.entity_type, o.entity_id)}</td>
                    <td>{formatBackendDateTime(o.down_at)}</td>
                    <td>{o.up_at ? formatBackendDateTime(o.up_at) : <span style={{ color: 'var(--danger)' }}>Ongoing</span>}</td>
                    <td style={{ textAlign: 'right' }}>{o.duration_seconds != null ? formatUptime(o.duration_seconds) : '-'}</td>
                  </tr>
                ))}
              </tbody>
            </DataTable>
          )}
        </section>

        <section aria-label="State changes">
          <h4>State changes ({days}d)</h4>
          {transitions.error && !transitions.data ? (
            <QueryError what="state changes" query={transitions} />
          ) : transitions.isPending ? (
            <LoadingState />
          ) : !transitions.data?.transitions.length ? (
            <EmptyState compact message={`No state changes in the last ${days} days.`} />
          ) : (
            <DataTable>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Component</th>
                  <th>From</th>
                  <th>To</th>
                </tr>
              </thead>
              <tbody>
                {transitions.data.transitions.map((t) => (
                  <tr key={t.id}>
                    <td>{formatBackendDateTime(t.transition_at)}</td>
                    <td>{componentLabel(t.entity_type, t.entity_id)}</td>
                    <td><StatusBadge status={t.old_state} /></td>
                    <td><StatusBadge status={t.new_state} /></td>
                  </tr>
                ))}
              </tbody>
            </DataTable>
          )}
        </section>
      </div>
    </Modal>
  );
}
