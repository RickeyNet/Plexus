import { FormEvent, useId, useState } from 'react';

import { type IpamPendingAllocation, useCommitNextIp, useReleaseNextIp, useTakeNextIp } from '@/api/ipam';
import { Callout } from '@/components/Callout';
import { bitsOf, parseIpNetwork } from '@/lib/ipNetwork';

interface Props {
  subnet: string;
  /** The drill-down's VRF ('' none): the address is taken and allocated in it. */
  vrf: string;
  onChanged: () => void;
  /** The id of the hold shown here (null: none), so the list of holds leaves it out. */
  onHeld?: (id: number | null) => void;
}

const ROW_STYLE = { display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-2)', flexWrap: 'wrap' } as const;

/**
 * Takes the next free address of the subnet: the server holds it, then the
 * admin allocates it or gives it back. Not offered for a single address (/32, /128).
 */
export function TakeNextIp({ subnet, vrf, onChanged, onHeld }: Props) {
  const fid = useId();
  const take = useTakeNextIp();
  const commit = useCommitNextIp();
  const release = useReleaseNextIp();
  const [showForm, setShowForm] = useState(false);
  const [hostname, setHostname] = useState('');
  const [description, setDescription] = useState('');
  const [held, setHeld] = useState<IpamPendingAllocation | null>(null);
  const [allocated, setAllocated] = useState('');
  const [error, setError] = useState<string | null>(null);

  const net = parseIpNetwork(subnet);
  if (!net || net.len >= bitsOf(net.version)) return null;

  const busy = take.isPending || commit.isPending || release.isPending;

  /** Runs one request; the server's message is shown when it is refused. */
  const run = async (request: () => Promise<void>) => {
    setError(null);
    try {
      await request();
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const show = (hold: IpamPendingAllocation | null) => {
    setHeld(hold);
    onHeld?.(hold?.id ?? null);
  };

  const reset = () => {
    show(null);
    setShowForm(false);
    setHostname('');
    setDescription('');
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      const result = await take.mutateAsync({
        subnet,
        vrf_name: vrf,
        hostname: hostname.trim(),
        description: description.trim(),
      });
      show(result.allocation);
    });
  };

  const allocate = (hold: IpamPendingAllocation) =>
    run(async () => {
      await commit.mutateAsync(hold.id);
      setAllocated(hold.address);
      reset();
    });

  const giveBack = (hold: IpamPendingAllocation) =>
    run(async () => {
      await release.mutateAsync(hold.id);
      reset();
    });

  const callout = error && <Callout tone="danger">{error}</Callout>;

  if (held) {
    return (
      <div style={{ display: 'grid', gap: '0.6rem', marginTop: '0.65rem' }}>
        {callout}
        <div role="status">
          Next free address: <strong>{held.address}</strong>
          <div className="text-muted" style={{ fontSize: '0.9em' }}>
            Held for you for 15 minutes. Allocate it, or give it back.
          </div>
        </div>
        <div style={ROW_STYLE}>
          <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => giveBack(held)}>
            {release.isPending ? 'Giving back…' : 'Give back'}
          </button>
          <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={() => allocate(held)}>
            {commit.isPending ? 'Allocating…' : 'Allocate'}
          </button>
        </div>
      </div>
    );
  }

  if (!showForm) {
    return (
      <div style={{ marginTop: '0.5rem' }}>
        {allocated && (
          <div role="status" className="text-muted" style={{ marginBottom: '0.35rem' }}>
            Allocated {allocated}.
          </div>
        )}
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          onClick={() => {
            setAllocated('');
            setError(null);
            setShowForm(true);
          }}
        >
          Take next free IP
        </button>
      </div>
    );
  }

  return (
    <form onSubmit={submit} style={{ display: 'grid', gap: '0.6rem', marginTop: '0.65rem' }}>
      {callout}
      <div>
        <label className="form-label" htmlFor={`${fid}-hostname`}>
          Host name <span className="text-muted">(optional)</span>
        </label>
        <input
          id={`${fid}-hostname`}
          className="form-input"
          value={hostname}
          onChange={(e) => setHostname(e.target.value)}
          maxLength={255}
          placeholder="e.g. printer-floor2"
        />
      </div>
      <div>
        <label className="form-label" htmlFor={`${fid}-description`}>
          Description <span className="text-muted">(optional)</span>
        </label>
        <input
          id={`${fid}-description`}
          className="form-input"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          maxLength={255}
          placeholder="e.g. Managed by IT"
        />
      </div>
      <div style={ROW_STYLE}>
        <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => setShowForm(false)}>
          Cancel
        </button>
        <button type="submit" className="btn btn-primary btn-sm" disabled={busy}>
          {take.isPending ? 'Taking…' : 'Take address'}
        </button>
      </div>
    </form>
  );
}
