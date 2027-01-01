/** The same immutable plan on its alert, diagnosis and review pages. */
import { Link } from 'react-router';

import { type FixProposal, useFixInbox } from '@/api/fixProposals';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { alertDetailLink } from '@/lib/healthReason';

import { formatJobInputs } from './jobInputs';

export function ProposedFix({ fix, inbox = false }: { fix: FixProposal; inbox?: boolean }) {
  return (
    <section className="card card-sm stack stack-sm" aria-label="Proposed fix" style={{ overflowWrap: 'anywhere' }}>
      <strong>Proposed fix #{fix.id}: {fix.job_name} (version {fix.job_version})</strong>
      <div>
        Device: {fix.hostname} (#{fix.host_id}){fix.if_name && ` · ${fix.if_name}`} · Requested by {fix.requester}
      </div>
      <div>
        {fix.rule_name} matched {fix.finding_code ? `finding ${fix.finding_code} on run #${fix.run_id}` : fix.metric}
        {' at '}{formatBackendDateTime(fix.observed_at)}.
        {inbox && fix.alert_id != null && <> <Link to={alertDetailLink(fix.alert_id)}>Open alert #{fix.alert_id}</Link></>}
      </div>
      <div>Inputs: <code>{formatJobInputs(JSON.stringify(fix.inputs))}</code></div>
      <div>Recovery check: {fix.verification.check} must report {fix.verification.success}.</div>
      <div className="text-muted">
        This job would change the device. Nothing has been queued. {fix.require_change_window && 'A change window is required. '}
        Expires {formatBackendDateTime(fix.expires_at)}.
      </div>
    </section>
  );
}

export function FixReviewList() {
  const inbox = useFixInbox();
  if (inbox.isError) return <QueryError what="proposed fixes" query={inbox} />;
  return inbox.data?.map((fix) => <ProposedFix key={fix.id} fix={fix} inbox />);
}
