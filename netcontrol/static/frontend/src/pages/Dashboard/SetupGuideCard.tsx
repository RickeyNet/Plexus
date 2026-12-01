import { useId, useState } from 'react';
import { Link } from 'react-router';

import { useMonitoringConfig, useUpdateMonitoringConfig } from '@/api/settings';
import { useAddSource } from '@/components/AddSourceProvider-context';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { FieldError } from '@/components/FieldError';
import { ProgressBar } from '@/components/ProgressBar';

import { type NotSetUpEntry, type SetupStep, setupProgress } from './setupGuide';

/** The first-run checklist: each step with why it matters and where to do it. */
export function SetupGuideCard({ steps, onDismiss }: { steps: SetupStep[]; onDismiss: () => void }) {
  const headingId = useId();
  const { done, total } = setupProgress(steps);
  return (
    <section className="glass-card card dashboard-overview-card" aria-labelledby={headingId}>
      <div className="dashboard-overview-header">
        <h3 id={headingId} className="dashboard-overview-title">
          Get started with Plexus
        </h3>
        <div className="dashboard-setup-meta">
          <span className="text-muted">
            {done} of {total} done
          </span>
          <button type="button" className="btn btn-sm btn-ghost" onClick={onDismiss}>
            Hide guide
          </button>
        </div>
      </div>
      <ProgressBar value={total ? (done / total) * 100 : 0} tone="success" size="sm" label="Setup progress" />
      <ol className="dashboard-setup-steps">
        {steps.map((s, i) => (
          <SetupStepRow key={s.key} step={s} index={i} />
        ))}
      </ol>
    </section>
  );
}

function SetupStepRow({ step, index }: { step: SetupStep; index: number }) {
  const addSource = useAddSource();
  const [error, setError] = useState<string | null>(null);
  const errorId = useId();
  return (
    <li className={`dashboard-setup-step${step.done ? ' dashboard-setup-step-done' : ''}`}>
      <span className="dashboard-setup-mark" aria-hidden="true">
        {step.done ? '✓' : index + 1}
      </span>
      <div className="dashboard-setup-text">
        <strong>{step.title}</strong>
        <span className="text-muted">{step.why}</span>
        <FieldError id={errorId}>{error}</FieldError>
      </div>
      {step.done ? (
        <Badge tone="success" size="sm">
          Done
        </Badge>
      ) : step.action.enablePolling ? (
        <EnablePollingButton label={step.action.label} errorId={error ? errorId : undefined} onError={setError} />
      ) : step.action.addSource && addSource.available ? (
        <button type="button" className="btn btn-sm btn-secondary" onClick={addSource.open}>
          {step.action.label}
        </button>
      ) : (
        <Link to={step.action.to} className="btn btn-sm btn-secondary">
          {step.action.label}
        </Link>
      )}
    </li>
  );
}

/**
 * Turns monitoring polling on in place: reads the current settings and puts
 * them back whole with `enabled` set (the PUT replaces the whole config).
 * The settings query refetches on success, which marks the step done.
 */
function EnablePollingButton({
  label,
  errorId,
  onError,
}: {
  label: string;
  /** The error line, while it shows. */
  errorId?: string;
  onError: (message: string | null) => void;
}) {
  const config = useMonitoringConfig();
  const update = useUpdateMonitoringConfig();
  const [reading, setReading] = useState(false);

  async function enable() {
    onError(null);
    setReading(true);
    // Fresh settings, so a change saved elsewhere since the page loaded is kept.
    const current = await config.refetch();
    setReading(false);
    if (!current.data) {
      onError(`Could not read the monitoring settings: ${current.error?.message ?? 'no response'}`);
      return;
    }
    update.mutate(
      { ...current.data, enabled: true },
      { onError: (err) => onError(`Could not turn on polling: ${(err as Error).message}`) },
    );
  }

  return (
    <BusyButton
      className="btn btn-sm btn-secondary"
      busy={reading || update.isPending}
      busyLabel="Turning on…"
      aria-describedby={errorId}
      onClick={() => void enable()}
    >
      {label}
    </BusyButton>
  );
}

/** Stands in for the panels left out because what they need is not set up. */
export function NotSetUpCard({ entries }: { entries: NotSetUpEntry[] }) {
  const headingId = useId();
  return (
    <section className="glass-card card dashboard-overview-card" aria-labelledby={headingId}>
      <h3 id={headingId} className="dashboard-overview-title">
        Not set up yet
      </h3>
      <ul className="dashboard-setup-steps">
        {entries.map((e) => (
          <li key={e.key} className="dashboard-setup-step">
            <div className="dashboard-setup-text">
              <strong>{e.panels.join(', ')}</strong>
              <span className="text-muted">
                Needs: {e.needs}
                {e.askAdmin && ' Ask an administrator to set it up.'}
              </span>
            </div>
            {e.action && (
              <Link to={e.action.to} className="btn btn-sm btn-secondary">
                {e.action.label}
              </Link>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
