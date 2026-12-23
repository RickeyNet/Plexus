import { useState } from 'react';

import { type IpamPendingAllocation, useCommitNextIp, usePendingNextIps, useReleaseNextIp } from '@/api/ipam';
import { Callout } from '@/components/Callout';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';

import { TakeNextIp } from './TakeNextIp';

interface Props {
  subnet: string;
  /** The drill-down's VRF ('' none). */
  vrf: string;
  isAdmin: boolean;
  onChanged: () => void;
}

/** Next-IP in the drill-down: taking an address (admins), and the addresses being held. */
export function NextIp({ subnet, vrf, isAdmin, onChanged }: Props) {
  // The hold the take panel is showing: its buttons are there, not in the list.
  const [shown, setShown] = useState<number | null>(null);
  return (
    <>
      {isAdmin && <TakeNextIp subnet={subnet} vrf={vrf} onChanged={onChanged} onHeld={setShown} />}
      <HeldAddresses subnet={subnet} vrf={vrf} isAdmin={isAdmin} onChanged={onChanged} exclude={shown} />
    </>
  );
}

/** The unexpired holds, so one is not lost when what took it was closed. Nothing when there is none. */
function HeldAddresses({ subnet, vrf, isAdmin, onChanged, exclude }: Props & { exclude: number | null }) {
  const holdsQ = usePendingNextIps(subnet, vrf);
  const commit = useCommitNextIp();
  const release = useReleaseNextIp();
  const [error, setError] = useState<string | null>(null);

  const holds = (holdsQ.data?.allocations ?? []).filter((h) => h.id !== exclude);
  const busy = commit.isPending || release.isPending;

  const run = async (request: (id: number) => Promise<unknown>, hold: IpamPendingAllocation) => {
    setError(null);
    try {
      await request(hold.id);
      onChanged();
    } catch (err) {
      setError(`${hold.address}: ${(err as Error).message}`);
    }
  };

  if (holdsQ.isError && !holdsQ.data) return <QueryError what="held addresses" query={holdsQ} />;
  if (!holds.length && !error) return null;

  return (
    <div style={{ marginTop: '0.75rem' }}>
      {error && <Callout tone="danger">{error}</Callout>}
      {holds.length > 0 && (
        <>
          <div style={{ fontWeight: 600, marginBottom: '0.25rem' }}>Held Addresses</div>
          <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
            {holds.map((hold) => (
              <li
                key={hold.id}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 'var(--space-2)',
                  padding: '0.5rem 0',
                  borderBottom: '1px solid var(--border)',
                }}
              >
                <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
                  <strong>{hold.address}</strong> {hold.hostname}
                  <div className="text-muted" style={{ fontSize: '0.9em' }}>
                    Taken by {hold.created_by || 'unknown'} · expires {formatBackendDateTime(hold.expires_at)}
                  </div>
                </div>
                {isAdmin && (
                  <div style={{ display: 'flex', gap: 'var(--space-2)' }}>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      aria-label={`Give back ${hold.address}`}
                      disabled={busy}
                      onClick={() => run(release.mutateAsync, hold)}
                    >
                      Give back
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      aria-label={`Allocate ${hold.address}`}
                      disabled={busy}
                      onClick={() => run(commit.mutateAsync, hold)}
                    >
                      Allocate
                    </button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
