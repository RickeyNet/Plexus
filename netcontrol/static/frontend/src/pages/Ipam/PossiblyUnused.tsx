import { useId, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { type IpamReclaimableAllocation, useDeleteIpamAllocation, useIpamReclaimable } from '@/api/ipam';
import { useDialogs } from '@/components/DialogProvider-context';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { ShowMoreButton } from '@/components/ShowMoreButton';
import { formatBackendDateTime } from '@/lib/datetime';
import { formatCount } from '@/lib/formatCount';
import { useShowMore } from '@/lib/useShowMore';

const DAY_CHOICES = [1, 7, 14, 30];

/** Local allocations not seen for a while; admins remove them one at a time. */
export function PossiblyUnused() {
  const fid = useId();
  const isAdmin = useAuthStatus().data?.role === 'admin';
  // null: the server's default, the longest window up to 30 days.
  const [days, setDays] = useState<number | null>(null);
  const query = useIpamReclaimable(days);
  const data = query.data;
  const { visible, hiddenCount, showMore } = useShowMore(data?.allocations ?? [], 25);
  const { confirm, alert } = useDialogs();
  const remove = useDeleteIpamAllocation();

  const max = data?.max_days;
  const shownDays = days ?? data?.days;
  const choices = [...new Set([...DAY_CHOICES.filter((d) => !max || d <= max), ...(max ? [max] : []), ...(shownDays ? [shownDays] : [])])]
    .sort((a, b) => a - b);
  const silent = data?.silent_subnets ?? 0;

  const handleRemove = async (item: IpamReclaimableAllocation) => {
    const where = item.vrf_name ? ` in VRF ${item.vrf_name}` : '';
    if (
      !(await confirm({
        title: 'Remove local allocation',
        message: `Remove local allocation ${item.address}${where}? Not being seen does not prove the address is free.`,
        confirmLabel: 'Remove',
      }))
    )
      return;
    remove.mutate(item.id, {
      onError: (e) => {
        // It may have been removed by someone else: show what is there now.
        void query.refetch();
        void alert({ message: (e as Error).message, variant: 'error' });
      },
    });
  };

  return (
    <div className="card">
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.75rem', flexWrap: 'wrap', alignItems: 'center' }}>
        <h3 style={{ margin: 0 }}>Possibly unused</h3>
        <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
          <label htmlFor={fid} style={{ whiteSpace: 'nowrap' }}>Not seen for</label>
          <select
            id={fid}
            className="form-select form-input-sm"
            value={shownDays ?? ''}
            onChange={(e) => setDays(Number(e.target.value))}
          >
            {shownDays === undefined && <option value="">Default</option>}
            {choices.map((d) => (
              <option key={d} value={d}>
                {d === 1 ? '1 day' : `${d} days`}
              </option>
            ))}
          </select>
        </div>
      </div>
      <p className="text-muted" style={{ margin: '0.5rem 0' }}>
        Local allocations older than this that were not seen on the network in that time. A hint, not proof: check with
        the owner before you remove one.
      </p>
      {!data ? (
        query.isError ? <QueryError what="possibly unused allocations" query={query} /> : <LoadingState />
      ) : (
        <>
          {query.isError && <QueryError what="possibly unused allocations" query={query} />}
          {silent > 0 && (
            <p style={{ margin: '0 0 0.5rem' }}>
              {formatCount(silent)} {silent === 1 ? 'subnet was' : 'subnets were'} left out because nothing was seen there.
            </p>
          )}
          {visible.length === 0 ? (
            <p className="text-muted" style={{ margin: 0 }}>
              No allocation looks unused.
            </p>
          ) : (
            <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
              {visible.map((item) => (
                <li key={item.id} style={{ padding: '0.6rem 0', borderBottom: '1px solid var(--border)', lineHeight: 1.45 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.75rem', alignItems: 'center' }}>
                    <strong>{item.address}</strong>
                    {isAdmin && (
                      <button
                        type="button"
                        className="btn btn-danger btn-xs"
                        aria-label={`Remove ${item.address}`}
                        disabled={remove.isPending}
                        onClick={() => void handleRemove(item)}
                      >
                        Remove
                      </button>
                    )}
                  </div>
                  <div style={{ overflowWrap: 'anywhere' }}>{item.hostname || 'No host name'}</div>
                  <div className="text-muted" style={{ fontSize: '0.85em' }}>
                    <div>
                      Subnet {item.subnet} · VRF: {item.vrf_name || 'Global'}
                    </div>
                    <div>Allocated on {formatBackendDateTime(item.allocated_at)}</div>
                    <div>Last seen: {formatBackendDateTime(item.last_seen, 'No record')}</div>
                  </div>
                </li>
              ))}
            </ul>
          )}
          <ShowMoreButton hiddenCount={hiddenCount} onClick={showMore} style={{ marginTop: '0.5rem' }} />
        </>
      )}
    </div>
  );
}
