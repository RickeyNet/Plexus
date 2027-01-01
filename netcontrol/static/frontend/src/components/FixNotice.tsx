/** One notice for all pending proposals, shared across both app shells. */
import { Link } from 'react-router';

import { useFixInbox } from '@/api/fixProposals';
import { Callout } from '@/components/Callout';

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
