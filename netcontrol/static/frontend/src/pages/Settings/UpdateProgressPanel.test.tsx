import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { UpdateProgress, UpdateRequest, UpdateResult, UpdateStage } from '@/api/adminUpdates';

import { type UpdateProgressPanelProps, UpdateProgressPanel } from './UpdateProgressPanel';
import { updateStepsModel } from './updateSteps';

const REQUEST: UpdateRequest = {
  id: 'req-1',
  action: 'upgrade',
  mode: 'image',
  channel: 'release',
  target_version: '1.5.0',
  requested_by: 'admin',
  requested_at: '2026-11-30T10:00:00Z',
};

const IMAGE_PLAN: UpdateStage['steps'] = ['snapshot', 'download', 'host_files', 'restart', 'health'];

function result(status: UpdateResult['status']): UpdateResult {
  return {
    id: 'req-1',
    status,
    started_at: '2026-11-30T10:00:05Z',
    finished_at: status === 'running' ? null : '2026-11-30T10:03:00Z',
    exit_code: status === 'running' ? null : status === 'success' ? 0 : 1,
    message: status === 'failed' ? 'health check failed' : 'ok',
    request: REQUEST,
  };
}

function progressWith(
  stage: UpdateStage | null,
  status: UpdateResult['status'] | null,
  extra: Partial<UpdateProgress> = {},
): UpdateProgress {
  return {
    agent_installed: true,
    pending: null,
    in_progress: status === 'running' ? REQUEST : null,
    result: status ? result(status) : null,
    log_tail: '==> step: download',
    rollback_available: false,
    rollback: null,
    current: { version: '1.4.0', git_sha: null },
    stage,
    ...extra,
  };
}

const states = (p: UpdateProgress) => updateStepsModel(p)?.steps.map((s) => s.state);

describe('updateStepsModel', () => {
  it('marks the steps before the current one done and the current one active while running', () => {
    const p = progressWith({ steps: IMAGE_PLAN, current: 'host_files', rolling_back: false }, 'running');
    const m = updateStepsModel(p)!;
    expect(m.steps.map((s) => s.state)).toEqual(['done', 'done', 'active', 'pending', 'pending']);
    expect(m.steps[2].label).toBe('Update the host files');
    expect(m.summary).toBe('Step 3 of 5');
    expect(m.done).toBe(2);
    expect(m.tone).toBe('primary');
  });

  it('shows every step pending before the first one starts', () => {
    const p = progressWith({ steps: IMAGE_PLAN, current: null, rolling_back: false }, 'running');
    expect(states(p)).toEqual(['pending', 'pending', 'pending', 'pending', 'pending']);
    expect(updateStepsModel(p)!.summary).toBe('Starting: 5 steps');
  });

  it('marks the failed step and puts the previous version back while rolling back', () => {
    const p = progressWith({ steps: IMAGE_PLAN, current: 'health', rolling_back: true }, 'running');
    const m = updateStepsModel(p)!;
    expect(m.steps.map((s) => s.state)).toEqual(['done', 'done', 'done', 'done', 'failed', 'active']);
    expect(m.steps[5].label).toBe('Put the previous version back');
    expect(m.summary).toBe('Step 5 of 5 failed. Putting the previous version back.');
    expect(m.tone).toBe('warning');
  });

  it('marks every step done after a successful run', () => {
    const plan: UpdateStage['steps'] = ['restore', 'restart', 'health'];
    const m = updateStepsModel(progressWith({ steps: plan, current: 'health', rolling_back: false }, 'success'))!;
    expect(m.steps.map((s) => s.state)).toEqual(['done', 'done', 'done']);
    expect(m.steps[0].label).toBe('Restore the previous version');
    expect(m.summary).toBe('All 3 steps done');
    expect(m.done).toBe(3);
  });

  it('says so when the previous version could not be put back either', () => {
    // Exit code 1, not 3: the way back failed too.
    const p = progressWith({ steps: IMAGE_PLAN, current: 'health', rolling_back: true }, 'failed');
    const m = updateStepsModel(p)!;
    expect(m.steps[5]).toMatchObject({ key: 'put_back', state: 'failed' });
    expect(m.steps[5].label).toBe('Put the previous version back');
    expect(m.summary).toBe('Step 5 of 5 failed. The previous version could not be put back.');
  });

  it('shows the restored previous version after a failed run that rolled back', () => {
    const p = progressWith({ steps: IMAGE_PLAN, current: 'health', rolling_back: true }, 'failed');
    p.result = { ...p.result!, exit_code: 3 };
    const m = updateStepsModel(p)!;
    expect(m.steps.map((s) => s.state)).toEqual(['done', 'done', 'done', 'done', 'failed', 'done']);
    expect(m.steps[5].label).toBe('Previous version restored');
    expect(m.summary).toBe('Step 5 of 5 failed. Previous version restored.');
    expect(m.tone).toBe('danger');
  });

  it('leaves the steps after the failed one pending when nothing was rolled back', () => {
    const plan: UpdateStage['steps'] = ['snapshot', 'download', 'build', 'restart', 'health'];
    const p = progressWith({ steps: plan, current: 'build', rolling_back: false }, 'failed');
    expect(states(p)).toEqual(['done', 'done', 'failed', 'pending', 'pending']);
    expect(updateStepsModel(p)!.summary).toBe('Step 3 of 5 failed.');
  });

  it('has no steps without a stage (older upgrade script) or for a request still queued', () => {
    expect(updateStepsModel(progressWith(null, 'running'))).toBeNull();
    expect(updateStepsModel(progressWith(null, null))).toBeNull();
    expect(updateStepsModel(undefined)).toBeNull();
    const queued = progressWith(
      { steps: IMAGE_PLAN, current: 'health', rolling_back: false },
      'success',
      { pending: REQUEST },
    );
    expect(updateStepsModel(queued)).toBeNull();
  });
});

function panel(progress: UpdateProgress, overrides: Partial<UpdateProgressPanelProps> = {}) {
  return renderToStaticMarkup(
    <UpdateProgressPanel
      progress={progress}
      busy={progress.in_progress != null}
      actionMsg={null}
      waitingForRestart={false}
      outageSeconds={null}
      reloadIn={null}
      onReloadNow={() => {}}
      rollbackDisabled={false}
      rollbackPending={false}
      onRollback={() => {}}
      {...overrides}
    />,
  );
}

describe('UpdateProgressPanel', () => {
  it('lists the steps with their state in words, above the log', () => {
    const html = panel(
      progressWith({ steps: IMAGE_PLAN, current: 'download', rolling_back: false }, 'running'),
    );
    expect(html).toContain('Step 2 of 5');
    expect(html).toContain('<ol aria-label="Update steps"');
    expect(html).toMatch(/aria-current="step"[^>]*>.*Download the new version.*Running/);
    expect(html).toMatch(/Back up the database<\/span><span[^>]*>Done</);
    expect(html).toMatch(/Check that Plexus answers<\/span><span[^>]*>Not started</);
    expect(html).toContain('role="progressbar"');
    expect(html.indexOf('Update steps')).toBeLessThan(html.indexOf('==&gt; step: download'));
  });

  it('renders no step list without a stage, as before', () => {
    const html = panel(progressWith(null, 'running'));
    expect(html).toContain('Running: upgrade to 1.5.0');
    expect(html).toContain('==&gt; step: download');
    expect(html).not.toContain('<ol');
    expect(html).not.toContain('progressbar');
  });

  it('says Plexus is restarting with the outage time and keeps the steps and log', () => {
    const html = panel(
      progressWith({ steps: IMAGE_PLAN, current: 'restart', rolling_back: false }, 'running'),
      { waitingForRestart: true, outageSeconds: 75 },
    );
    expect(html).toContain('Plexus is restarting. This page reconnects by itself.');
    expect(html).toContain('(1:15)');
    expect(html).not.toContain('Waiting for Plexus to restart');
    expect(html).toContain('Step 4 of 5');
    expect(html).toContain('==&gt; step: download');
  });

  it('waits for the restart while Plexus still answers', () => {
    const html = panel(
      progressWith({ steps: IMAGE_PLAN, current: 'download', rolling_back: false }, 'running'),
      { waitingForRestart: true },
    );
    expect(html).toContain('Waiting for Plexus to restart into the new version');
  });

  it('says which build answers while the host still checks it', () => {
    const html = panel(
      progressWith({ steps: IMAGE_PLAN, current: 'health', rolling_back: false }, 'running'),
      { waitingForRestart: true, restartedInto: 'v1.5.0 (bbb2222)' },
    );
    expect(html).toContain('Plexus answers as v1.5.0 (bbb2222). Waiting for the host to finish its checks');
  });

  it('counts down to the reload after a successful update, with Reload now', () => {
    const html = panel(
      progressWith({ steps: IMAGE_PLAN, current: 'health', rolling_back: false }, 'success'),
      { actionMsg: 'Restarted into v1.5.0.', reloadIn: 3 },
    );
    expect(html).toContain('Restarted into v1.5.0.');
    expect(html).toContain('Reloading in 3 s');
    expect(html).toContain('>Reload now</button>');
    expect(html).toContain('All 5 steps done');
  });
});
