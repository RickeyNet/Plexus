import { useState } from 'react';
import { Link } from 'react-router';

import { describeRemotePlan, useApproveJob, useDenyJob, useJobApprovals, type Job } from '@/api/jobs';
import { useWorkflowApprovals, useWorkflowRunAction, type WorkflowApproval } from '@/api/workflows';
import { ApprovalSection } from '@/components/ApprovalSection';
import { Badge } from '@/components/Badge';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';

import { jobTargetLabel } from './helpers';
import { formatJobInputs } from './jobInputs';
import { workflowRunPath } from './workflows';

/** The server filters both queues to decisions this approver may make. */
export function ApprovalsTab() {
  const jobs = useJobApprovals();
  const steps = useWorkflowApprovals();

  if (!jobs.error && !steps.error && jobs.data?.length === 0 && steps.data?.length === 0) {
    return (
      <EmptyState
        message="No jobs or workflow steps are waiting for your approval"
        description="Jobs and workflow runs you started need another approver."
      />
    );
  }
  return (
    <div className="stack">
      {steps.error && <QueryError what="workflow steps awaiting approval" query={steps} />}
      {jobs.error && <QueryError what="jobs awaiting approval" query={jobs} />}
      {(jobs.isPending || steps.isPending) && <LoadingState />}
      {!steps.error && steps.data?.map((step) => (
        <WorkflowApprovalRow key={`${step.run_id}:${step.step}:${step.waiting_since}`} step={step} />
      ))}
      {jobs.data?.map((job) => (
        <ApprovalRow key={job.id} job={job} />
      ))}
    </div>
  );
}

function WorkflowApprovalRow({ step }: { step: WorkflowApproval }) {
  const { confirm, alert } = useDialogs();
  const decision = useWorkflowRunAction(step.run_id);
  const [comment, setComment] = useState('');
  const run = `${step.workflow_name || 'Workflow'}: run ${step.run_id}`;

  async function decide(kind: 'approve' | 'deny') {
    const approve = kind === 'approve';
    const next = step.follows
      .filter((link) => link.on === 'always' || link.on === (approve ? 'success' : 'failure'))
      .map((link) => link.name);
    const ok = await confirm({
      title: `${approve ? 'Approve' : 'Deny'} step "${step.step_name}"`,
      message: `${run} will mark this step as ${approve ? 'successful' : 'failed'}.` +
        (next.length ? ` Steps that may follow: ${next.join(', ')}.` : ''),
      confirmLabel: approve ? 'Approve step' : 'Deny step',
      confirmVariant: approve ? 'primary' : 'danger',
    });
    if (!ok) return;
    try {
      await decision.mutateAsync({
        stateRev: step.state_rev,
        action: { kind, step: step.step, comment },
      });
    } catch (error) {
      void alert({ message: (error as Error).message, variant: 'error' });
    }
  }

  return (
    <div className="card card-sm stack stack-sm" style={{ overflowWrap: 'anywhere' }}>
      <div><strong>Workflow step: {step.step_name}</strong> • <Link to={workflowRunPath(step.run_id)}>{run}</Link></div>
      <div className="text-muted">
        Started by {step.started_by || 'unknown'} • {step.host_count} device{step.host_count === 1 ? '' : 's'}
      </div>
      {step.note && <div style={{ whiteSpace: 'pre-wrap' }}>{step.note}</div>}
      {step.deadline_utc && <div>Deadline: {formatBackendDateTime(step.deadline_utc)}</div>}
      {step.follows.map((link) => (
        <div key={link.step}>
          {link.on === 'success' ? 'If approved' : link.on === 'failure' ? 'If denied or timed out' : 'Either way'}: {link.name}
        </div>
      ))}
      <ApprovalSection
        heading="Step approval:"
        status="pending"
        requestedAt={step.waiting_since ?? undefined}
        approvedBy=""
        approvedAt=""
        comment=""
        canApprove
        approverInput={comment}
        onApproverInput={setComment}
        isPending={decision.isPending}
        busyAction={decision.isPending ? (decision.variables.action.kind === 'approve' ? 'approve' : 'reject') : null}
        onApprove={() => void decide('approve')}
        onReject={() => void decide('deny')}
        rejectLabel="Deny"
      />
    </div>
  );
}

export function ApprovalRow({ job }: { job: Job }) {
  const { confirm, alert } = useDialogs();
  const approve = useApproveJob();
  const deny = useDenyJob();
  const [comment, setComment] = useState('');
  const isDry = Boolean(job.dry_run);
  const name = job.playbook_name || `Job #${job.id}`;
  const inputs = formatJobInputs(job.parameters);
  const onError = (e: unknown) => void alert({ message: (e as Error).message, variant: 'error' });

  async function handleApprove() {
    const ok = await confirm({
      title: `Approve job #${job.id}`,
      message: `Approve "${name}" requested by ${job.launched_by || 'unknown'}? It joins the queue and runs ${isDry ? 'as a dry run' : 'live, applying changes to devices'}.`,
      confirmLabel: 'Approve',
      confirmVariant: 'primary',
    });
    if (!ok) return;
    approve.mutate({ id: job.id, comment }, { onError });
  }

  async function handleDeny() {
    const ok = await confirm({
      title: `Deny job #${job.id}`,
      message: `Deny "${name}" requested by ${job.launched_by || 'unknown'}? The job ends as denied and never runs; the requester can retry it to ask again.`,
      confirmLabel: 'Deny job',
      confirmVariant: 'danger',
    });
    if (!ok) return;
    deny.mutate({ id: job.id, comment }, { onError });
  }

  return (
    <div className="card card-sm">
      <div style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
        #{job.id} {name}
        <Badge tone={isDry ? 'warning' : 'danger'} solid>
          {isDry ? 'Dry run' : 'Commit'}
        </Badge>
      </div>
      <div className="text-muted" style={{ fontSize: '0.85rem', margin: '0.25rem 0 0.5rem' }}>
        {jobTargetLabel(job)} • requested by {job.launched_by || 'unknown'}
        {job.queued_at && <> • {formatBackendDateTime(job.queued_at)}</>}
      </div>
      {job.remote_plan && <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
        {describeRemotePlan(JSON.parse(job.remote_plan))}
      </div>}
      {inputs && (
        <div className="text-muted" style={{ fontSize: '0.85rem', marginBottom: '0.5rem', overflowWrap: 'anywhere' }}>
          Inputs: {inputs}
        </div>
      )}
      <ApprovalSection
        heading="Approval:"
        status={job.approval_status || 'pending'}
        approvedBy={job.approved_by || ''}
        approvedAt={job.approved_at || ''}
        comment={job.approval_comment || ''}
        canApprove
        approverInput={comment}
        onApproverInput={setComment}
        isPending={approve.isPending || deny.isPending}
        busyAction={approve.isPending ? 'approve' : deny.isPending ? 'reject' : null}
        onApprove={() => void handleApprove()}
        onReject={() => void handleDeny()}
        rejectLabel="Deny"
      />
    </div>
  );
}
