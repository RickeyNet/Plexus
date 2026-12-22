import { useAuthStatus } from '@/api/auth';
import { usePollHostNow } from '@/api/monitoring';
import { BusyButton } from '@/components/BusyButton';
import { useCanWriteHost } from '@/pages/Configuration/scopeGating';
import { canWriteFeature } from '@/lib/tabGating';

/**
 * Poll now on the device page: reads this one device at once. Shown only to
 * who may change it (monitoring write access and the device's group); the
 * server checks both again.
 */
export function PollNowButton({ hostId }: { hostId: number }) {
  const canWriteHost = useCanWriteHost();
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data) && canWriteHost(hostId);
  const poll = usePollHostNow(hostId);
  if (!canWrite) return null;
  const result = poll.data;
  return (
    <>
      <BusyButton
        className="btn btn-sm btn-secondary"
        busy={poll.isPending}
        busyLabel="Polling…"
        title="Poll this device now instead of waiting for its next scheduled poll"
        onClick={() => poll.mutate()}
      >
        Poll now
      </BusyButton>
      {poll.isError && (
        <span role="alert" className="text-danger" style={{ alignSelf: 'center', fontSize: '0.88em' }}>
          Not polled: {poll.error.message}
        </span>
      )}
      {result && !poll.isPending && !poll.isError && result.hosts_polled > 0 && (
        <span role="status" className={result.errors > 0 ? 'text-danger' : 'text-muted'} style={{ alignSelf: 'center', fontSize: '0.88em' }}>
          {result.errors > 0
            ? `Polled, with ${result.errors} ${result.errors === 1 ? 'error' : 'errors'}`
            : 'Polled just now'}
        </span>
      )}
      {result && !poll.isPending && !poll.isError && result.hosts_polled === 0 && result.message && (
        <span role="status" className="text-muted" style={{ alignSelf: 'center', fontSize: '0.88em' }}>
          {result.message}
        </span>
      )}
    </>
  );
}
