import { Link } from 'react-router';

import { type GeoFlaggedHost, useGeoSiteFlagged } from '@/api/floorPlan';
import { Badge } from '@/components/Badge';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { deviceLabel } from '@/lib/devicePath';
import { countLabel } from '@/lib/formatCount';
import { healthState, reasonLine, reasonLink } from '@/lib/healthReason';
import { ALERT_SOURCES } from '@/pages/Monitoring/helpers';

import { siteCounts } from './siteGeography';

/** The devices of one site that are down, unreachable, critical or warning, with why. */
export function SiteFlaggedModal({ siteId, onClose }: { siteId: number; onClose: () => void }) {
  const query = useGeoSiteFlagged(siteId);
  const data = query.data;
  return (
    <Modal isOpen title={data ? `Flagged devices: ${data.name}` : 'Flagged devices'} size="large" onClose={onClose}>
      {query.isError && <QueryError what="the site's flagged devices" query={query} />}
      {query.isPending && <LoadingState />}
      {!query.isError && data && <FlaggedList counts={data.health_counts} hosts={data.hosts} />}
    </Modal>
  );
}

export function FlaggedList({ counts, hosts }: { counts: Record<string, number>; hosts: readonly GeoFlaggedHost[] }) {
  const all = siteCounts({ health_counts: counts });
  if (hosts.length === 0) {
    return (
      <EmptyState
        compact
        message="No flagged devices"
        description={all ? `Devices at this site: ${all}.` : 'This site has no devices you can see.'}
      />
    );
  }
  return (
    <>
      <p className="text-muted">
        {`${countLabel(hosts.length, 'flagged device', 'flagged devices')}. Devices at this site: ${all}.`}
      </p>
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {hosts.map((host) => {
          const state = healthState(host.state);
          const reason = host.monitoring?.top_reason;
          const link = reason ? reasonLink(reason, host.host_id) : null;
          const more = (host.monitoring?.reason_count ?? 0) - 1;
          return (
            <li key={host.host_id} style={{ padding: '0.4rem 0', borderBottom: '1px solid var(--border)' }}>
              <Badge tone={state.tone} size="sm">{state.label}</Badge>{' '}
              {host.monitoring ? (
                <DeviceLink hostId={host.host_id} name={host.hostname} address={host.ip_address} />
              ) : deviceLabel(host.host_id, host.hostname, host.ip_address)}
              {reason && (
                <div className="text-muted">
                  {reasonLine(reason, { sources: ALERT_SOURCES })}
                  {more > 0 && ` · ${countLabel(more, 'more reason', 'more reasons')}`}
                  {link && (
                    <>
                      {' · '}
                      <Link to={link.to}>{link.label}</Link>
                    </>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </>
  );
}
