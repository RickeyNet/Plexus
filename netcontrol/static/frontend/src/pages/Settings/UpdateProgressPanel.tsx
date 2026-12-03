import type { UpdateProgress } from '@/api/adminUpdates';
import { BusyButton } from '@/components/BusyButton';
import { Callout, type CalloutTone } from '@/components/Callout';
import { ProgressBar } from '@/components/ProgressBar';
import { formatBackendDateTime, formatClock } from '@/lib/datetime';

import { type UpdateStepState, type UpdateStepsModel, updateStepsModel } from './updateSteps';

export const AGENT_MISSING =
  'Host updater not installed — run deploy/bootstrap.sh on the server to enable in-app installs.';

const mutedSmall = { fontSize: 'var(--text-xs)' } as const;

const STEP_STATE_TEXT: Record<UpdateStepState, string> = {
  done: 'Done',
  active: 'Running',
  failed: 'Failed',
  pending: 'Not started',
};

function StepIcon({ state }: { state: UpdateStepState }) {
  const box = {
    width: 'var(--space-4)',
    display: 'inline-flex',
    justifyContent: 'center',
    flex: '0 0 auto',
  } as const;
  if (state === 'active') {
    return (
      <span style={box} aria-hidden="true">
        <span className="backup-spinner" />
      </span>
    );
  }
  const glyph = { done: '✓', failed: '✕', pending: '○' }[state];
  const color = {
    done: 'var(--success)',
    failed: 'var(--danger)',
    pending: 'var(--text-muted)',
  }[state];
  return (
    <span style={{ ...box, color, fontWeight: 700 }} aria-hidden="true">
      {glyph}
    </span>
  );
}

/** The steps of an update run: each one done, running, failed or not started. */
export function UpdateSteps({ model }: { model: UpdateStepsModel }) {
  const total = model.steps.length;
  return (
    <div style={{ display: 'grid', gap: 'var(--space-2)' }}>
      <div style={{ fontSize: 'var(--text-sm)', fontWeight: 600 }}>{model.summary}</div>
      <ProgressBar
        value={(model.done / total) * 100}
        tone={model.tone}
        size="sm"
        label={`Update steps: ${model.done} of ${total} done`}
      />
      <ol
        aria-label="Update steps"
        style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: 'var(--space-1)' }}
      >
        {model.steps.map((step) => (
          <li
            key={step.key}
            aria-current={step.state === 'active' ? 'step' : undefined}
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 'var(--space-2)',
              fontSize: 'var(--text-sm)',
              fontWeight: step.state === 'active' || step.state === 'failed' ? 600 : undefined,
              color: step.state === 'pending' ? 'var(--text-muted)' : undefined,
            }}
          >
            <StepIcon state={step.state} />
            <span>{step.label}</span>
            <span className="text-muted" style={mutedSmall}>
              {STEP_STATE_TEXT[step.state]}
            </span>
          </li>
        ))}
      </ol>
    </div>
  );
}

export interface UpdateProgressPanelProps {
  progress: UpdateProgress | undefined;
  busy: boolean;
  actionMsg: string | null;
  /** This page queued an update and is watching for the restart. */
  waitingForRestart: boolean;
  /** The build that answers after the restart, while the host still checks it; null before. */
  restartedInto?: string | null;
  /** Seconds Plexus has not answered while the watched update restarts it; null while it answers. */
  outageSeconds: number | null;
  /** Seconds to the automatic reload after a successful update; null when none is due. */
  reloadIn: number | null;
  onReloadNow: () => void;
  rollbackDisabled: boolean;
  rollbackPending: boolean;
  onRollback: () => void;
}

export function UpdateProgressPanel({
  progress,
  busy,
  actionMsg,
  waitingForRestart,
  restartedInto = null,
  outageSeconds,
  reloadIn,
  onReloadNow,
  rollbackDisabled,
  rollbackPending,
  onRollback,
}: UpdateProgressPanelProps) {
  if (!progress) return null;
  const { result, pending, in_progress: running } = progress;
  if (!result && !pending && !running && !actionMsg && !progress.rollback_available) {
    return null;
  }

  let statusLine: string;
  if (pending) {
    statusLine = `Queued: ${pending.action} to ${pending.target_version || 'previous version'} — waiting for the host updater.`;
  } else if (running || result?.status === 'running') {
    const req = running ?? result?.request;
    statusLine = `Running: ${req?.action ?? 'update'}${req?.target_version ? ` to ${req.target_version}` : ''}…`;
  } else if (result) {
    statusLine = `Last run ${result.status === 'success' ? 'succeeded' : 'failed'}: ${result.message}`;
  } else {
    statusLine = 'No update has been run from the UI yet.';
  }
  const tone: CalloutTone =
    busy ? 'info' : result?.status === 'failed' ? 'danger' : result?.status === 'success' ? 'success' : 'info';
  const started = formatBackendDateTime(result?.started_at, '');
  const finished = formatBackendDateTime(result?.finished_at, '');
  const steps = updateStepsModel(progress);

  return (
    <section aria-labelledby="update-progress-heading">
      <h4 id="update-progress-heading" style={{ margin: '0 0 var(--space-2) 0' }}>Update progress</h4>
      <div style={{ display: 'grid', gap: 'var(--space-2)' }}>
        <Callout tone={tone} role="note" title={statusLine}>
          {(started || finished) && !pending && (
            <div className="text-muted" style={mutedSmall}>
              {started && <>Started {started}</>}
              {started && finished && ' · '}
              {finished && <>Finished {finished}</>}
            </div>
          )}
        </Callout>
        {actionMsg && (
          <div
            className={/failed/i.test(actionMsg) ? 'text-danger' : 'text-muted'}
            style={{ fontSize: 'var(--text-sm)' }}
          >
            {actionMsg}
          </div>
        )}
        {reloadIn != null && (
          <div
            style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-3)', fontSize: 'var(--text-sm)' }}
          >
            <span>{`Reloading in ${reloadIn} s`}</span>
            <button type="button" className="btn btn-primary btn-sm" onClick={onReloadNow}>
              Reload now
            </button>
          </div>
        )}
        {outageSeconds != null ? (
          // Only the sentence is a live region: the ticking clock would be
          // announced every second.
          <div style={{ fontSize: 'var(--text-sm)' }}>
            <span role="status">Plexus is restarting. This page reconnects by itself.</span>{' '}
            <span className="text-muted">({formatClock(outageSeconds)})</span>
          </div>
        ) : (
          waitingForRestart && (
            <div className="text-muted" style={mutedSmall}>
              {restartedInto
                ? `Plexus answers as ${restartedInto}. Waiting for the host to finish its checks…`
                : 'Waiting for Plexus to restart into the new version…'}
            </div>
          )
        )}
        {steps && <UpdateSteps model={steps} />}
        {progress.log_tail && (
          <pre className="job-output" style={{ margin: 0 }}>
            {progress.log_tail}
          </pre>
        )}
        {progress.rollback_available && (
          <div>
            <BusyButton
              className="btn btn-secondary btn-sm"
              busy={rollbackPending}
              busyLabel="Queueing…"
              disabled={rollbackDisabled || !progress.agent_installed}
              title={!progress.agent_installed ? AGENT_MISSING : undefined}
              onClick={onRollback}
            >
              Roll back to previous
            </BusyButton>
            {progress.rollback?.target && (
              <span className="text-muted" style={{ ...mutedSmall, marginLeft: 'var(--space-2)' }}>
                {progress.rollback.target}
              </span>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
