import { Link } from 'react-router';

import type { HealthReason, HostHealth } from '@/api/monitoring';
import { Badge } from '@/components/Badge';
import { DeviceLink } from '@/components/DeviceLink';
import { deviceLabel } from '@/lib/devicePath';
import { countLabel } from '@/lib/formatCount';
import { healthState, reasonLine, reasonLink } from '@/lib/healthReason';
import { ALERT_SOURCES } from '@/pages/Monitoring/helpers';

/** One device of a flagged-devices list: its state, name and why it is flagged. */
export function FlaggedHostItem({
  hostId,
  hostname,
  address,
  state,
  reason,
  moreReasons = 0,
  canOpen = true,
}: {
  hostId: number;
  hostname: string | null;
  address: string | null;
  state: HostHealth['state'];
  reason?: HealthReason | null;
  moreReasons?: number;
  /** False for a caller who may not open the device's page. */
  canOpen?: boolean;
}) {
  const badge = healthState(state);
  const link = reason ? reasonLink(reason, hostId) : null;
  return (
    <li style={{ padding: '0.4rem 0', borderBottom: '1px solid var(--border)' }}>
      <Badge tone={badge.tone} size="sm">{badge.label}</Badge>{' '}
      {canOpen ? (
        <DeviceLink hostId={hostId} name={hostname} address={address} />
      ) : deviceLabel(hostId, hostname, address)}
      {reason && (
        <div className="text-muted">
          {reasonLine(reason, { sources: ALERT_SOURCES })}
          {moreReasons > 0 && ` · ${countLabel(moreReasons, 'more reason', 'more reasons')}`}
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
}
