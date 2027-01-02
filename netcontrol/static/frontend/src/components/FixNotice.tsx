/** Scoped notices and recovery results shared across both app shells. */
import { Link } from 'react-router';

import { type FixResult, useFixInbox, useFixNotices } from '@/api/fixProposals';
import { Callout } from '@/components/Callout';
import { formatBackendDateTime } from '@/lib/datetime';
import { alertDetailLink } from '@/lib/healthReason';

export function FixOutcome({ fix }: { fix: FixResult }) {
  const message = fix.state === 'verified' ? 'Recovery verified.'
    : fix.state === 'still_failing' ? 'The fix did not work. The condition was still present.'
    : fix.state === 'unknown' ? 'Could not confirm recovery. Inspect the device.'
    : fix.state === 'verifying' ? 'Checking recovery…'
    : fix.state === 'stale' ? 'Withdrawn because the plan or source changed.'
    : fix.state === 'approved' ? 'Queued' : fix.state;
  const decision = fix.job_id != null ? 'Approved' : fix.state === 'denied' ? 'Denied'
    : fix.state === 'cancelled' ? 'Cancelled' : null;
  return (
    <span>
      Fix #{fix.id}{fix.job_id != null && ` · Job #${fix.job_id}`}: {message}
      {decision && fix.decided_by && (
        <> · {decision} by {fix.decided_by}
          {fix.decided_at && ` at ${formatBackendDateTime(fix.decided_at)}`}</>
      )}
      {!!fix.rule_disabled && <strong> Fix rule #{fix.rule_id} was switched off after three failures.</strong>}
      {fix.check_poll_id && ` Poll #${fix.check_poll_id}.`}
      {fix.ended_at && ` ${formatBackendDateTime(fix.ended_at)}`}
    </span>
  );
}

export function FixResultNotices() {
  const notices = useFixNotices();
  if (notices.isError || !notices.data?.length) return null;
  return (
    <Callout tone="warning">
      <details>
        <summary>
          {notices.data.length === 1 ? 'One fix needs attention.' : `${notices.data.length} fixes need attention.`}
          {notices.data.some(f => f.rule_disabled) && ' A fix rule was switched off.'}
        </summary>
        {notices.data.map(fix => (
          <div key={fix.id}>
            <FixOutcome fix={fix} />
            {fix.alert_id && <> <Link to={alertDetailLink(fix.alert_id)}>Open alert #{fix.alert_id}</Link></>}
          </div>
        ))}
      </details>
    </Callout>
  );
}

export function FixNotice() {
  const inbox = useFixInbox();
  const count = inbox.data?.length;
  if (inbox.isError || !count) return null;
  return (
    <Callout tone="info" action={<Link to="/approvals">Review fixes</Link>}>
      {count === 1 ? 'One proposed fix needs your review.' : `${count} proposed fixes need your review.`}
    </Callout>
  );
}
