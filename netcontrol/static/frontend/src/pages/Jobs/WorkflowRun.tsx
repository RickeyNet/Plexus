import { type ReactNode, useId, useState } from 'react';
import { Link } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import {
  runHasNotEnded,
  useWorkflowRun,
  useWorkflowRunAction,
  useWorkflowRuns,
  useWorkflows,
  type WorkflowRun,
  type WorkflowRunAction,
  type WorkflowRunDetail,
  type WorkflowRunStep,
} from '@/api/workflows';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { DefinitionList } from '@/components/DefinitionList';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { canWriteFeature } from '@/lib/tabGating';

import { jobPath } from './schedules';
import {
  RUN_STATE_BADGES,
  STARTED_VIA,
  STEP_CHOICE_LABELS,
  STEP_STATE_BADGES,
  WORKFLOW_PATH,
  runReasonText,
  stepReasonText,
  stepValues,
  workflowRunPath,
} from './workflows';

// The server's limit on an approval comment.
const APPROVAL_COMMENT_MAX = 2000;

/** What the server said when it refused an action, in one line. */
function refusalText(err: unknown): string {
  return err instanceof Error && err.message ? err.message : 'That did not work. Try again.';
}

/** "Check, Change" for the steps in `state`, by name. */
function namesIn(steps: WorkflowRunStep[], states: WorkflowRunStep['state'][]): string {
  return steps.filter((s) => states.includes(s.state)).map((s) => s.name).join(', ');
}

/** One line that says where the run is; read out when it changes. */
function progressText(run: WorkflowRunDetail): string {
  const ended = run.steps.filter((s) => ['success', 'failed', 'skipped', 'cancelled'].includes(s.state)).length;
  const parts = [`${ended} of ${run.steps.length} step${run.steps.length === 1 ? '' : 's'} ended.`];
  const running = namesIn(run.steps, ['queued']);
  const approval = namesIn(run.steps, ['awaiting_approval']);
  const held = namesIn(run.steps, ['blocked', 'interrupted']);
  if (running) parts.push(`Running: ${running}.`);
  if (approval) parts.push(`Waiting for approval: ${approval}.`);
  if (held) parts.push(`Held until someone chooses: ${held}.`);
  return parts.join(' ');
}

/**
 * The page of one run (`/job-workflows/runs/<id>`): every step with its
 * state and its job, read again every few seconds until the run has ended.
 * The buttons are the ones the server says this viewer may use: cancel and
 * the choices on a held step for the starter or an admin, approve and deny
 * for an approver, and running a failed run again from a failed step.
 */
export function WorkflowRunPage({ runId }: { runId: number }) {
  const { data: auth } = useAuthStatus();
  const canWrite = canWriteFeature('jobs', auth);
  const runQ = useWorkflowRun(runId);
  const workflowsQ = useWorkflows();
  const actionMut = useWorkflowRunAction(runId);
  const { confirm } = useDialogs();
  const [refusal, setRefusal] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const run = runQ.data;

  async function act(key: string, action: WorkflowRunAction) {
    if (!run || busy) return;
    setRefusal('');
    setBusy(key);
    try {
      await actionMut.mutateAsync({ stateRev: run.state_rev, action });
    } catch (err) {
      setRefusal(refusalText(err));
      // The run may have moved on: show it as it is now.
      void runQ.refetch();
    } finally {
      setBusy(null);
    }
  }

  async function cancelRun() {
    if (
      await confirm({
        title: 'Cancel this run',
        message: 'Its jobs that wait or run are cancelled. Steps that have not started never do, a rollback included.',
        confirmLabel: 'Cancel Run',
        cancelLabel: 'Keep Running',
        confirmVariant: 'danger',
      })
    ) {
      await act('cancel', { kind: 'cancel' });
    }
  }

  async function rerunFrom(step: WorkflowRunStep) {
    if (!run) return;
    if (
      await confirm({
        title: `Run again from "${step.name}"`,
        message:
          `"${step.name}" and every step after it run again, as ${run.started_by || 'the person who started the run'} and on the same devices. ` +
          'Steps before it keep their results. The jobs that already ran stay in the job list.',
        confirmLabel: 'Run Again',
        confirmVariant: 'primary',
      })
    ) {
      await act(`rerun:${step.key}`, { kind: 'rerun', step: step.key });
    }
  }

  async function choose(step: WorkflowRunStep, choice: WorkflowRunStep['choices'][number]) {
    if (choice !== 'retry') {
      const asWhat = choice === 'succeeded' ? 'succeeded' : 'failed';
      const ok = await confirm({
        title: `Continue "${step.name}" as ${asWhat}`,
        message:
          choice === 'succeeded'
            ? 'The run goes on as if this step had succeeded. Nothing checks the devices: do that first.'
            : 'The run goes on as if this step had failed, so the steps that follow a failure start.',
        confirmLabel: STEP_CHOICE_LABELS[choice],
        confirmVariant: 'primary',
      });
      if (!ok) return;
    }
    await act(`${choice}:${step.key}`, { kind: 'resolve', step: step.key, choice });
  }

  const current = run?.workflow_id != null ? workflowsQ.data?.find((w) => w.id === run.workflow_id) : undefined;
  const live = runHasNotEnded(run);

  return (
    <>
      <div><Link to={WORKFLOW_PATH}>← All workflows</Link></div>

      {runQ.error && !run ? (
        <QueryError what="this run" query={runQ} />
      ) : (
        runQ.isPending && <LoadingState />
      )}

      {run && (
        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-4)', flexWrap: 'wrap', marginBottom: '0.75rem' }}>
            <h2 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap', fontSize: '1.1rem', overflowWrap: 'anywhere' }}>
              {run.workflow_name || 'Workflow'}: run {run.id}
              <Badge tone={RUN_STATE_BADGES[run.state].tone}>{RUN_STATE_BADGES[run.state].label}</Badge>
            </h2>
            {run.can_cancel && canWrite && (
              <BusyButton className="btn btn-sm btn-danger" busy={busy === 'cancel'} disabled={busy != null} onClick={() => void cancelRun()}>
                Cancel Run
              </BusyButton>
            )}
          </div>
          <p role="status" style={{ margin: '0 0 0.75rem' }}>
            {progressText(run)}
            {live && <span className="text-muted"> This page updates on its own until the run ends.</span>}
          </p>
          {runReasonText(run) && <p style={{ margin: '0 0 0.75rem' }}>{runReasonText(run)}</p>}
          {run.state === 'held' && (
            <p style={{ margin: '0 0 0.75rem' }}>
              Nothing more starts until the person who started the run, or an admin, chooses what to do with each held step or cancels the run.
            </p>
          )}
          {refusal && <div role="alert" style={{ color: 'var(--danger)', marginBottom: '0.75rem' }}>{refusal}</div>}
          <DefinitionList
            label="Run"
            rows={[
              ['Started by', (run.started_by || 'none') + (STARTED_VIA[run.started_via ?? ''] ?? '')],
              ['Started', formatBackendDateTime(run.started_at)],
              [live ? 'Time limit' : 'Ended', formatBackendDateTime(live ? run.deadline_utc : run.finished_at)],
              [
                'Workflow',
                run.workflow_id == null
                  ? `Version ${run.workflow_version}. The workflow was deleted since.`
                  : current && current.version !== run.workflow_version
                    ? `Started from version ${run.workflow_version}; the workflow is now version ${current.version}.`
                    : `Version ${run.workflow_version}`,
              ],
              ...(Object.keys(run.inputs ?? {}).length > 0
                ? [[
                    'Inputs',
                    <ul key="inputs" style={{ margin: 0, paddingLeft: '1.2rem' }}>
                      {Object.entries(run.inputs).map(([name, value]) => (
                        <li key={name} style={{ overflowWrap: 'anywhere' }}>{name}: {String(value)}</li>
                      ))}
                    </ul>,
                  ] as [string, ReactNode]]
                : []),
            ]}
          />
        </div>
      )}

      {run && (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Steps</h3>
          {run.steps.length === 0 ? (
            <EmptyState message="This run has no steps." />
          ) : (
            <ol aria-label="Steps of this run" style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
              {run.steps.map((step) => (
                <StepRow
                  key={step.key}
                  step={step}
                  canWrite={canWrite}
                  busy={busy}
                  onChoose={(choice) => void choose(step, choice)}
                  onDecide={(kind, comment) => void act(`${kind}:${step.key}`, { kind, step: step.key, comment })}
                  onRerun={() => void rerunFrom(step)}
                />
              ))}
            </ol>
          )}
        </div>
      )}
    </>
  );
}

function StepRow({
  step,
  canWrite,
  busy,
  onChoose,
  onDecide,
  onRerun,
}: {
  step: WorkflowRunStep;
  canWrite: boolean;
  /** The action in flight, if any: every button waits for it. */
  busy: string | null;
  onChoose: (choice: WorkflowRunStep['choices'][number]) => void;
  onDecide: (kind: 'approve' | 'deny', comment: string) => void;
  onRerun: () => void;
}) {
  const commentId = useId();
  const [comment, setComment] = useState('');
  const badge = STEP_STATE_BADGES[step.state];
  const reason = stepReasonText(step);
  const values = stepValues(step.outputs);
  const counted = step.hosts_ok + step.hosts_failed + step.hosts_skipped > 0;
  const choices = canWrite ? step.choices : [];
  const decided = step.kind === 'approval' && step.decided_by && ['success', 'failed'].includes(step.state);

  return (
    <li className="card card-sm" data-step={step.key}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 'var(--space-4)', flexWrap: 'wrap' }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap', overflowWrap: 'anywhere' }}>
            {step.name}
            <Badge tone={badge.tone}>{badge.label}</Badge>
            {step.kind === 'job' && step.commit && <Badge tone="danger">Commit</Badge>}
            {step.attempt > 1 && <Badge>Attempt {step.attempt}</Badge>}
          </div>
          <div className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.25rem', overflowWrap: 'anywhere' }}>
            {step.kind === 'approval'
              ? 'Approval'
              : `Saved job: ${step.saved_job_name || 'not named'} • ${step.host_count} device${step.host_count === 1 ? '' : 's'}`}
            {counted && ` • ${step.hosts_ok} finished, ${step.hosts_failed} failed, ${step.hosts_skipped} skipped`}
          </div>
          {step.note && <div style={{ fontSize: '0.85rem', marginTop: '0.25rem', overflowWrap: 'anywhere' }}>{step.note}</div>}
          {reason && <div style={{ fontSize: '0.85rem', marginTop: '0.25rem', overflowWrap: 'anywhere' }}>{reason}</div>}
          {step.state === 'awaiting_approval' && step.deadline_utc && (
            <div style={{ fontSize: '0.85rem', marginTop: '0.25rem' }}>Waits for an answer until {formatBackendDateTime(step.deadline_utc)}.</div>
          )}
          {decided && (
            <div style={{ fontSize: '0.85rem', marginTop: '0.25rem', overflowWrap: 'anywhere' }}>
              {step.state === 'success' ? 'Approved' : 'Denied'} by {step.decided_by} at {formatBackendDateTime(step.decided_at)}
              {step.comment && `: ${step.comment}`}
            </div>
          )}
          {values.length > 0 && (
            <div style={{ fontSize: '0.85rem', marginTop: '0.25rem', overflowWrap: 'anywhere' }}>
              Passed on: {values.map(([name, value]) => `${name} = ${value}`).join(', ')}
            </div>
          )}
        </div>
        <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', alignItems: 'center' }}>
          {step.job_id != null && <Link to={jobPath(step.job_id)}>Job #{step.job_id} output</Link>}
          {choices.map((choice) => (
            <BusyButton
              key={choice}
              className={`btn btn-sm ${choice === 'retry' ? 'btn-primary' : 'btn-secondary'}`}
              busy={busy === `${choice}:${step.key}`}
              disabled={busy != null}
              onClick={() => onChoose(choice)}
            >
              {STEP_CHOICE_LABELS[choice]}
            </BusyButton>
          ))}
          {step.can_rerun && canWrite && (
            <BusyButton className="btn btn-sm btn-primary" busy={busy === `rerun:${step.key}`} disabled={busy != null} onClick={onRerun}>
              Run Again from This Step
            </BusyButton>
          )}
        </div>
      </div>
      {step.can_decide && (
        <div style={{ marginTop: '0.5rem', display: 'flex', gap: '0.5rem', alignItems: 'flex-end', flexWrap: 'wrap' }}>
          <div className="form-group" style={{ flex: '1 1 16rem', margin: 0 }}>
            <label className="form-label" htmlFor={commentId}>Comment (optional)</label>
            <input
              id={commentId}
              className="form-input"
              value={comment}
              maxLength={APPROVAL_COMMENT_MAX}
              onChange={(e) => setComment(e.target.value)}
            />
          </div>
          <BusyButton className="btn btn-sm btn-primary" busy={busy === `approve:${step.key}`} disabled={busy != null} onClick={() => onDecide('approve', comment)}>
            Approve Step
          </BusyButton>
          <BusyButton className="btn btn-sm btn-danger" busy={busy === `deny:${step.key}`} disabled={busy != null} onClick={() => onDecide('deny', comment)}>
            Deny Step
          </BusyButton>
        </div>
      )}
    </li>
  );
}

/** Past and present runs the viewer may see, newest first; each opens its page. */
export function WorkflowRunList() {
  const runsQ = useWorkflowRuns();
  const runs = runsQ.data ?? [];
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Runs</h3>
      <p className="text-muted" style={{ marginTop: 0 }}>Runs that ended are kept as long as jobs are, then deleted with them.</p>
      {runsQ.error && !runsQ.data ? (
        <QueryError what="the runs" query={runsQ} />
      ) : runsQ.isPending ? (
        <LoadingState />
      ) : runs.length === 0 ? (
        <EmptyState message="No workflow has been run yet, or none that you may see." />
      ) : (
        <DataTable compact aria-label="Workflow runs">
          <thead>
            <tr>
              <th>Run</th>
              <th>Workflow</th>
              <th>Result</th>
              <th>Started by</th>
              <th>Started</th>
              <th>Ended</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => <RunListRow key={run.id} run={run} />)}
          </tbody>
        </DataTable>
      )}
    </div>
  );
}

function RunListRow({ run }: { run: WorkflowRun }) {
  const badge = RUN_STATE_BADGES[run.state];
  return (
    <tr>
      <td><Link to={workflowRunPath(run.id)}>Run {run.id}</Link></td>
      <td style={{ overflowWrap: 'anywhere' }}>{run.workflow_name || '-'}</td>
      <td><Badge size="sm" tone={badge.tone}>{badge.label}</Badge></td>
      <td>{run.started_by || '-'}</td>
      <td>{formatBackendDateTime(run.started_at)}</td>
      <td>{runHasNotEnded(run) ? 'Not yet' : formatBackendDateTime(run.finished_at)}</td>
    </tr>
  );
}
