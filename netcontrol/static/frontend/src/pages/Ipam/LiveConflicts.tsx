import { useAuthStatus } from '@/api/auth';
import { type IpamLiveConflict, useIpamLiveConflicts } from '@/api/ipam';
import { QueryError } from '@/components/QueryError';
import { ShowMoreButton } from '@/components/ShowMoreButton';
import { formatBackendDateTime } from '@/lib/datetime';
import { canUseFeature } from '@/lib/tabGating';
import { useShowMore } from '@/lib/useShowMore';

const TITLE = 'Seen on the network with two MACs';

function Conflict({ conflict }: { conflict: IpamLiveConflict }) {
  return (
    <div style={{ padding: '0.8rem 0', borderBottom: '1px solid var(--border)' }}>
      <div>
        <strong style={{ color: 'var(--danger)' }}>{conflict.address}</strong>
        <span className="text-muted" style={{ marginLeft: '0.5rem', fontSize: '0.85em' }}>
          VRF: {conflict.vrf_name || 'Global'}
        </span>
      </div>
      {conflict.holders.map((holder) => (
        <div key={holder.mac_address} style={{ marginTop: '0.45rem', lineHeight: 1.45 }}>
          <code>{holder.mac_address}</code>
          {holder.seen_by.map((seen, i) => (
            <div key={i} className="text-muted">
              <strong style={{ color: 'var(--text)' }}>{seen.hostname || 'Unknown host'}</strong>
              {seen.interface && <span> · {seen.interface}</span>}
              <span> · last seen {formatBackendDateTime(seen.last_seen)}</span>
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

/** Addresses the ARP tables hold with two MACs; nothing without MAC Tracking. */
export function LiveConflicts() {
  const allowed = canUseFeature('mac-tracking', useAuthStatus().data);
  const query = useIpamLiveConflicts(allowed);
  const { visible, hiddenCount, showMore } = useShowMore(query.data?.conflicts ?? [], 25);
  const failed = query.isError && query.data === undefined;
  // The server blanks the MACs when the feature was taken away since sign-in.
  if (!allowed || query.data?.mac_visible === false) return null;
  if (!failed && !query.data) return null;

  return (
    <div style={{ marginTop: '1rem' }}>
      <h4 style={{ margin: '0 0 0.4rem' }}>{TITLE}</h4>
      {failed ? (
        <QueryError what="addresses seen with two MACs" query={query} />
      ) : visible.length === 0 ? (
        <p className="text-muted" style={{ margin: 0 }}>
          No address was seen with two MACs in recent ARP tables.
        </p>
      ) : (
        <>
          {visible.map((c) => (
            <Conflict key={`${c.vrf_name} ${c.subnet} ${c.address}`} conflict={c} />
          ))}
          <ShowMoreButton hiddenCount={hiddenCount} onClick={showMore} style={{ marginTop: '0.5rem' }} />
        </>
      )}
    </div>
  );
}
