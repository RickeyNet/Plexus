import { type GeoFlaggedHost, useGeoSiteFlagged } from '@/api/floorPlan';
import { EmptyState } from '@/components/EmptyState';
import { FlaggedHostItem } from '@/components/FlaggedHostItem';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { countLabel } from '@/lib/formatCount';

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
        {hosts.map((host) => (
          <FlaggedHostItem
            key={host.host_id}
            hostId={host.host_id}
            hostname={host.hostname}
            address={host.ip_address}
            state={host.state}
            reason={host.monitoring?.top_reason}
            moreReasons={(host.monitoring?.reason_count ?? 0) - 1}
            canOpen={!!host.monitoring}
          />
        ))}
      </ul>
    </>
  );
}
