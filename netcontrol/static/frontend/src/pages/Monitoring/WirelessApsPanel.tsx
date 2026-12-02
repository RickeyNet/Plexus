import { useAuthStatus } from '@/api/auth';
import { useHostAccessPoints } from '@/api/wireless';
import { canWriteFeature } from '@/lib/tabGating';

import { AccessPointTable } from './AccessPointTable';
import { apStateCounts } from './wireless';

/**
 * The access points of a wireless controller on its device page; renders
 * nothing for a host that has none.
 */
export function WirelessApsPanel({ hostId }: { hostId: number }) {
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data);
  const query = useHostAccessPoints(hostId);
  const aps = query.data?.access_points ?? [];
  if (aps.length === 0) return null;
  const counts = apStateCounts(aps);

  return (
    <div className="card">
      <div style={{ fontWeight: 600 }}>Access Points</div>
      <div className="text-muted" style={{ fontSize: 'var(--text-sm)', marginBottom: 'var(--space-2)' }}>
        {`${counts.up} of ${aps.length} joined${counts.down ? `, ${counts.down} down` : ''}. Select an access point for its history.`}
      </div>
      <AccessPointTable aps={aps} utilThreshold={query.data?.util_threshold ?? 80} canWrite={canWrite} hideController />
    </div>
  );
}
