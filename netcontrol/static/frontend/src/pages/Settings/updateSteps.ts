import {
  UPDATE_EXIT_ROLLED_BACK,
  type UpdateProgress,
  type UpdateStageKey,
  isUpdateBusy,
} from '@/api/adminUpdates';

export type UpdateStepState = 'done' | 'active' | 'failed' | 'pending';

export interface UpdateStepView {
  /** A stage key, or `put_back` for the trailing step of a rollback after a failed check. */
  key: UpdateStageKey | 'put_back';
  label: string;
  state: UpdateStepState;
}

export interface UpdateStepsModel {
  steps: UpdateStepView[];
  /** "Step 2 of 5", "All 5 steps done", "Step 4 of 5 failed. …" */
  summary: string;
  /** Steps done, for the bar: done of `steps.length`. */
  done: number;
  tone: 'primary' | 'warning' | 'success' | 'danger';
}

export const UPDATE_STAGE_LABELS: Record<UpdateStageKey, string> = {
  snapshot: 'Back up the database',
  download: 'Download the new version',
  host_files: 'Update the host files',
  build: 'Build the image',
  restart: 'Restart the services',
  health: 'Check that Plexus answers',
  restore: 'Restore the previous version',
};

const PUT_BACK_RUNNING = 'Put the previous version back';
const PUT_BACK_DONE = 'Previous version restored';

/**
 * The step list of the last update run, from `progress.stage` and the run's
 * outcome. Null when there is nothing to show as steps: an older upgrade
 * script without step markers, nothing run yet, or a request that is only
 * queued (the stage then still describes the run before it).
 */
export function updateStepsModel(progress: UpdateProgress | undefined): UpdateStepsModel | null {
  const stage = progress?.stage;
  if (!progress || !stage || stage.steps.length === 0) return null;
  const running = progress.in_progress != null || progress.result?.status === 'running';
  if (!running && isUpdateBusy(progress)) return null; // queued, not started
  const status = running ? 'running' : progress.result?.status;
  if (status !== 'running' && status !== 'success' && status !== 'failed') return null;

  const n = stage.steps.length;
  const at = stage.current ? stage.steps.indexOf(stage.current) : -1;
  const label = (key: UpdateStageKey) => UPDATE_STAGE_LABELS[key] ?? key;
  const list = (stateOf: (i: number) => UpdateStepState): UpdateStepView[] =>
    stage.steps.map((key, i) => ({ key, label: label(key), state: stateOf(i) }));
  const beforeAt = (atState: UpdateStepState) => (i: number): UpdateStepState =>
    i < at ? 'done' : i === at ? atState : 'pending';
  const count = (steps: UpdateStepView[]) => steps.filter((s) => s.state === 'done').length;
  const failedAt = at >= 0 ? `Step ${at + 1} of ${n} failed.` : 'The update failed.';

  if (status === 'success') {
    const steps = list(() => 'done');
    return { steps, summary: `All ${n} steps done`, done: n, tone: 'success' };
  }

  if (stage.rolling_back) {
    const finished = status === 'failed';
    // The way back can fail too: only this exit code says it worked.
    const restored = finished && progress.result?.exit_code === UPDATE_EXIT_ROLLED_BACK;
    const putBack: UpdateStepState = !finished ? 'active' : restored ? 'done' : 'failed';
    const steps = [
      ...list(beforeAt('failed')),
      {
        key: 'put_back' as const,
        label: restored ? PUT_BACK_DONE : PUT_BACK_RUNNING,
        state: putBack,
      },
    ];
    const outcome = !finished
      ? 'Putting the previous version back.'
      : restored
        ? 'Previous version restored.'
        : 'The previous version could not be put back.';
    return {
      steps,
      summary: `${failedAt} ${outcome}`,
      done: count(steps),
      tone: finished ? 'danger' : 'warning',
    };
  }

  if (status === 'failed') {
    const steps = list(beforeAt('failed'));
    return { steps, summary: failedAt, done: count(steps), tone: 'danger' };
  }

  const steps = list(beforeAt('active'));
  return {
    steps,
    summary: at >= 0 ? `Step ${at + 1} of ${n}` : `Starting: ${n} steps`,
    done: count(steps),
    tone: 'primary',
  };
}
