/** The same immutable plan on its alert, diagnosis and review pages. */
import { Link } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { type FixProposal, useFixControl, useFixDecision, useFixInbox, useFixStatus } from '@/api/fixProposals';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { FixOutcome } from '@/components/FixNotice';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { alertDetailLink } from '@/lib/healthReason';
import { canUseFeature } from '@/lib/tabGating';

import { formatJobInputs } from './jobInputs';

export function ProposedFix({ fix }: { fix: FixProposal }) {
  const { data: auth } = useAuthStatus();
  return canUseFeature('jobs.approve', auth) && canUseFeature('jobs', auth) && !auth?.object_scope?.read_only
    ? <SourceReview fix={fix} />
    : <FixPlan fix={fix} />;
}

function SourceReview({ fix }: { fix: FixProposal }) {
  // Feature access alone is insufficient: only the inbox enforces reviewer
  // groups, write scope and separation from the requester and run starter.
  const inbox = useFixInbox();
  const eligible = !inbox.isError && inbox.data?.find(item =>
    item.id === fix.id && item.revision === fix.revision && item.alert_id === fix.alert_id && item.host_id === fix.host_id);
  return eligible ? <FixPlan fix={eligible} review /> : <FixPlan fix={fix} />;
}

function FixPlan({ fix, review, inbox }: { fix: FixProposal; review?: boolean; inbox?: boolean }) {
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
      {fix.dry_run?.length ? (
        <details>
          <summary>Dry run · {fix.dry_run.length} {fix.dry_run.length === 1 ? 'command' : 'commands'}</summary>
          <p>Commands generated from the proposed inputs. No connection to the device was made.</p>
          <pre style={{ whiteSpace: 'pre-wrap' }}>{fix.dry_run.join('\n')}</pre>
        </details>
      ) : !fix.gate.block && <div className="text-muted">No dry run available for this task.</div>}
      <div>Recovery check: {fix.verification.check} must report {fix.verification.success}.</div>
      <div className="text-muted">
        This job would change the device. Nothing has been queued. {fix.require_change_window && 'A change window is required. '}
        Expires {formatBackendDateTime(fix.expires_at)}.
      </div>
      {fix.gate.block && <strong>{fix.gate.block}</strong>}
      {fix.gate.warning && <strong>{fix.gate.warning}</strong>}
      {review && <ReviewActions key={fix.id} fix={fix} />}
    </section>
  );
}

function ReviewActions({ fix }: { fix: FixProposal }) {
  const { confirm, alert } = useDialogs();
  const decide = useFixDecision();
  async function send(decision: 'approve' | 'deny') {
    const approve = decision === 'approve';
    if (!await confirm({
      title: `${approve ? 'Approve' : 'Deny'} fix #${fix.id}`,
      message: approve
        ? `Run "${fix.job_name}" live on ${fix.hostname}? This can interrupt service. ${fix.gate.warning ?? ''}`
        : `Deny "${fix.job_name}" on ${fix.hostname}? This proposal cannot be reopened.`,
      confirmLabel: approve ? (fix.gate.warning ? 'Acknowledge and approve' : 'Approve fix') : 'Deny fix',
      confirmVariant: 'danger',
    })) return;
    try {
      const result = await decide.mutateAsync({
        id: fix.id, revision: fix.revision, decision, warning_ack: approve ? fix.gate.ack : undefined,
      });
      await alert({ message: approve
        ? `Fix #${fix.id} approved. Job #${result.job_id} was queued for ${fix.requester}.`
        : `Fix #${fix.id} denied. No job was queued.` });
    } catch (e) {
      await alert({ message: (e as Error).message, variant: 'error' });
    }
  }
  return (
    <div className="btn-group">
      <BusyButton className="btn btn-secondary btn-sm" busy={decide.isPending} onClick={() => void send('deny')}>Deny fix</BusyButton>
      <BusyButton className="btn btn-primary btn-sm" busy={decide.isPending} disabled={!!fix.gate.block}
        onClick={() => void send('approve')}>Approve fix</BusyButton>
    </div>
  );
}

export function FixControl() {
  const { control, change } = useFixControl();
  const { confirm, alert } = useDialogs();
  if (control.isError) return <QueryError what="fix controls" query={control} />;
  if (!control.data) return null;
  const enabled = !!control.data.enabled;
  const { recovery_available: available, interrupted } = control.data;
  const label = enabled ? 'Stop all fixes' : 'Enable fixes';
  async function toggle() {
    if (await confirm({
      title: label, confirmLabel: label, confirmVariant: 'danger',
      message: enabled
        ? 'Cancel pending and queued fixes and stop running fixes at their next safe point? Commands already sent may have changed a device.'
        : 'Allow new proposals from enabled rules? Approved fixes can change devices. Every queue server must support fix approvals.',
    })) change.mutate(!enabled, { onError: (e) => void alert({ message: e.message, variant: 'error' }) });
  }
  return (
    <div className="card card-sm stack stack-sm">
      <div>
        {available ? `Fixes are ${enabled ? 'enabled' : 'off'} across this installation.`
          : 'Live fixes are unavailable until recovery checks are installed.'}{' '}
        {(enabled || available) && (
          <BusyButton className={enabled ? 'btn btn-danger btn-sm' : 'btn btn-secondary btn-sm'} busy={change.isPending}
            onClick={() => void toggle()}>{label}</BusyButton>
        )}
      </div>
      {interrupted.map((fix) => (
        <div key={fix.id}>
          Interrupted fix #{fix.id} · Job #{fix.job_id} · Started {formatBackendDateTime(fix.started_at)}.
          {' '}Original device #{fix.host_id}: {fix.ip_address}{fix.serial_number && ` (serial ${fix.serial_number})`}.{' '}
          <FixAction id={fix.id} revision={fix.revision} inspect />
        </div>
      ))}
    </div>
  );
}

function FixAction({ id, revision, inspect }: { id: number; revision: number; inspect: boolean }) {
  const decide = useFixDecision();
  const { confirm, alert } = useDialogs();
  const label = inspect ? 'Confirm inspection' : 'Cancel fix';
  async function act() {
    if (await confirm({
      title: `${label} #${id}`, confirmLabel: label, confirmVariant: 'danger',
      message: inspect ? 'Have you confirmed the runner stopped and inspected the device for partial changes? This releases its reservation.'
        : 'Stop this fix at the next safe point? Check the device for changes already made.',
    })) decide.mutate({ id, revision, decision: inspect ? 'inspected' : 'cancel' },
      { onError: (e) => void alert({ message: e.message, variant: 'error' }) });
  }
  return (
    <BusyButton className="btn btn-danger btn-sm" busy={decide.isPending}
      onClick={() => void act()}>{label}</BusyButton>
  );
}

export function FixOrigin({ id, canCancel, admin }: { id: number; canCancel: boolean; admin: boolean }) {
  const { data, isError } = useFixStatus(id);
  if (!data || isError) return null;
  const running = data.state === 'running';
  const inspect = running && data.interrupted;
  return (
    <div>
      {running ? `Fix #${id}: ${inspect ? 'Runner not responding. Inspect the device.'
        : data.stop_requested ? 'Stop requested. Check for partial changes.' : 'running'}`
        : <FixOutcome fix={data} />}
      {data.alert_id && <> · <Link to={alertDetailLink(data.alert_id)}>Alert #{data.alert_id}</Link></>}
      {' '}
      {(inspect ? admin : canCancel && !data.stop_requested && (running || data.state === 'approved')) && (
        <FixAction id={id} revision={data.revision} inspect={inspect} />
      )}
    </div>
  );
}

export function FixReviewList() {
  const inbox = useFixInbox();
  if (inbox.isError) return <QueryError what="proposed fixes" query={inbox} />;
  if (inbox.isPending) return <LoadingState text="Loading proposed fixes…" />;
  return (
    <section className="stack stack-sm" aria-label="Fixes awaiting your review">
      <h3>Fixes awaiting your review ({inbox.data.length})</h3>
      {inbox.data.map((fix) => <FixPlan key={fix.id} fix={fix} review inbox />)}
    </section>
  );
}
