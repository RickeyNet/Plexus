// @vitest-environment jsdom
// The page of one workflow run and the list of runs, with the real hooks on
// a stubbed server: the page follows a run that moves on without a reload,
// a failed run is run again from its failed step, an approver answers, and
// someone without the right gets no button.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { RUN_REFETCH_MS, type WorkflowApproval, type WorkflowRun, type WorkflowRunDetail, type WorkflowRunStep } from '@/api/workflows';
import { formatBackendDateTime } from '@/lib/datetime';

import { Jobs } from './Jobs';
import { WorkflowRunList, WorkflowRunPage } from './WorkflowRun';
import { WorkflowsTab } from './WorkflowsTab';
import { workflowRunIdFromPath, workflowRunPath } from './workflows';

const state = vi.hoisted(() => ({
  auth: {} as Record<string, unknown>,
  confirm: vi.fn(),
  alert: vi.fn(),
}));

vi.mock('@/api/auth', () => ({
  useAuthStatus: () => ({ data: state.auth }),
  useIsAdmin: () => state.auth.role === 'admin',
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: state.confirm, alert: state.alert }),
}));

const WRITER = { role: 'user', feature_access: ['jobs', 'jobs.write'] };
const READER = { role: 'user', feature_access: ['jobs'] };
const APPROVER = { role: 'user', feature_access: ['jobs', 'jobs.approve'] };

function step(key: string, name: string, changes: Partial<WorkflowRunStep> = {}): WorkflowRunStep {
  return {
    key,
    name,
    kind: 'job',
    state: 'waiting',
    reason: '',
    reason_text: '',
    attempt: 1,
    saved_job_name: `${name} job`,
    commit: false,
    job_id: null,
    job_status: '',
    hosts_ok: 0,
    hosts_failed: 0,
    hosts_skipped: 0,
    host_count: 2,
    outputs: {},
    deadline_utc: null,
    started_at: null,
    finished_at: null,
    decided_by: '',
    decided_at: null,
    comment: '',
    note: '',
    can_decide: false,
    choices: [],
    can_rerun: false,
    ...changes,
  };
}

function run(changes: Partial<WorkflowRunDetail> = {}): WorkflowRunDetail {
  return {
    id: 7,
    workflow_id: 3,
    workflow_name: 'Branch VLAN change',
    workflow_version: 2,
    exclusive: true,
    state: 'running',
    reason: '',
    state_rev: 4,
    started_by: 'operator-a',
    started_at: '2026-12-30T10:00:00+00:00',
    deadline_utc: '2026-12-31T10:00:00+00:00',
    finished_at: null,
    cancelled_by: '',
    can_cancel: false,
    inputs: { vlan_id: 120 },
    graph: {},
    steps: [],
    ...changes,
  };
}

const PASSED = { state: 'success' as const, job_status: 'success', hosts_ok: 2 };

/** The check passed and the change runs. */
const CHANGE_RUNS = run({
  can_cancel: true,
  steps: [
    step('check', 'Pre-check', { ...PASSED, job_id: 41 }),
    step('change', 'Change', { state: 'queued', job_id: 42, commit: true }),
    step('verify', 'Post-check'),
    step('rollback', 'Rollback'),
  ],
});

/** The change failed and the rollback ran: the run ended failed. */
const CHANGE_FAILED = run({
  state: 'failed',
  state_rev: 9,
  finished_at: '2026-12-30T10:20:00+00:00',
  steps: [
    step('check', 'Pre-check', { ...PASSED, job_id: 41 }),
    step('change', 'Change', { state: 'failed', job_status: 'failed', hosts_failed: 2, job_id: 42, commit: true, can_rerun: true }),
    step('verify', 'Post-check', { state: 'skipped' }),
    step('rollback', 'Rollback', { ...PASSED, job_id: 43 }),
  ],
});

interface Sent {
  method: string;
  path: string;
  body: unknown;
}

let host: HTMLDivElement;
let root: Root;
let client: QueryClient;
/** What `GET /api/workflow-runs/7` answers now. */
let stored: WorkflowRunDetail;
let listed: WorkflowRun[];
let approvals: WorkflowApproval[];
let jobApprovals: { id: number; playbook_name: string; launched_by: string }[];
/** What the next action answers: a run, or a refusal. */
let answer: (sent: Sent) => { status: number; body: unknown };
let sent: Sent[];

/** What the API client reads of an answer; nothing here needs a real timer to arrive. */
function json(status: number, body: unknown): Response {
  return {
    ok: status < 300,
    status,
    statusText: '',
    headers: new Headers({ 'content-type': 'application/json' }),
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

const reads = (path: string) => sent.filter((s) => s.method === 'GET' && s.path === path).length;
const posts = () => sent.filter((s) => s.method === 'POST');

const buttons = () => Array.from(host.querySelectorAll('button')).map((b) => b.textContent?.trim());
function button(text: string): HTMLButtonElement {
  const found = Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.trim() === text);
  if (!found) throw new Error(`no button "${text}"; there are: ${buttons().join(', ')}`);
  return found;
}
const stepRow = (key: string) => host.querySelector<HTMLElement>(`li[data-step="${key}"]`)!;
/** The state each step shows, by its key. */
const shown = () =>
  Object.fromEntries(
    Array.from(host.querySelectorAll<HTMLElement>('li[data-step]')).map((li) => [
      li.dataset.step,
      li.querySelector('.badge')?.textContent?.trim(),
    ]),
  );

/** Lets requests in flight answer and the page render them. */
async function settle(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
  // A read that starts on the last of those milliseconds is on the page one later.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1);
  });
}

async function click(el: HTMLElement) {
  await act(async () => {
    el.click();
    await vi.advanceTimersByTimeAsync(0);
  });
  await settle();
}

async function setValue(el: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

async function show(ui: ReactNode, path = workflowRunPath(7)) {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
      </QueryClientProvider>,
    );
  });
  await settle();
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers();
  state.auth = WRITER;
  state.confirm.mockReset().mockResolvedValue(true);
  state.alert.mockReset();
  stored = CHANGE_RUNS;
  listed = [];
  approvals = [];
  jobApprovals = [];
  sent = [];
  answer = () => ({ status: 200, body: stored });
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = String(url);
      const method = (init?.method ?? 'GET').toUpperCase();
      const request = { method, path, body: typeof init?.body === 'string' ? JSON.parse(init.body) : undefined };
      sent.push(request);
      if (method !== 'GET') {
        const { status, body } = answer(request);
        return json(status, body);
      }
      if (path === '/api/workflow-runs/7') return json(200, stored);
      if (path === '/api/workflow-runs/approvals') return json(200, approvals);
      if (path === '/api/jobs/approvals') return json(200, jobApprovals);
      if (path === '/api/workflow-runs') return json(200, listed);
      if (path === '/api/workflows') return json(200, []);
      return json(404, { detail: 'Not found' });
    }),
  );
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  client.clear();
  host.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('the page of a run', () => {
  it('shows the values a job handed on beside its counts when the job finishes', async () => {
    await show(<WorkflowRunPage runId={7} />);
    expect(stepRow('change').textContent).not.toContain('Passed on:');
    stored = run({
      state_rev: 5,
      steps: [
        CHANGE_RUNS.steps[0],
        step('change', 'Change', {
          ...PASSED, job_id: 42, commit: true,
          outputs: {
            status: 'success', job_id: 42, hosts_ok: 2, hosts_failed: 0, hosts_skipped: 0,
            devices_ok: [10, 11], devices_failed: [], uplink_count: 0, changed: false, site: 'Branch',
          },
        }),
        step('verify', 'Post-check', { state: 'queued', job_id: 43 }),
        step('rollback', 'Rollback', { state: 'skipped' }),
      ],
    });
    await settle(RUN_REFETCH_MS);
    const row = stepRow('change').textContent;
    expect(row).toContain('2 finished, 0 failed, 0 skipped');
    expect(row).toContain('Passed on: changed = no, site = Branch, uplink_count = 0');
    expect(stepRow('verify').textContent).not.toContain('Passed on:');
  });

  it('distinguishes an empty device list from a job that did not identify its devices', async () => {
    const empty = "None of this step's devices is in the list it takes from an earlier step, so it did not run.";
    const unknown = "This step runs only on devices an earlier step finished or failed on, and that step's job did not say which devices those were.";
    stored = run({
      state: 'held',
      steps: [
        step('check', 'Pre-check', { ...PASSED, job_id: 41, outputs: { devices_ok: [10, 11], devices_failed: [] } }),
        step('change', 'Change', { ...PASSED, job_id: 42 }),
        step('verify', 'Post-check', { state: 'skipped', reason: 'no_devices', reason_text: empty }),
        step('rollback', 'Rollback', { state: 'blocked', reason: 'devices_unknown', reason_text: unknown }),
      ],
    });
    await show(<WorkflowRunPage runId={7} />);
    expect(shown()).toMatchObject({ verify: 'Skipped', rollback: 'Held' });
    expect(stepRow('verify').textContent).toContain(empty);
    expect(stepRow('rollback').textContent).toContain(unknown);
  });

  it('shows each step as it moves on, without a reload, and stops asking once the run has ended', async () => {
    await show(<WorkflowRunPage runId={7} />);
    expect(shown()).toEqual({ check: 'Passed', change: 'Running', verify: 'Waiting', rollback: 'Waiting' });
    expect(host.querySelector('[role="status"]')?.textContent).toContain('1 of 4 steps ended. Running: Change.');
    expect(host.textContent).toContain('This page updates on its own until the run ends.');
    // Each job's output is one link away.
    const links = Array.from(host.querySelectorAll<HTMLAnchorElement>('li[data-step] a')).map((a) => [a.textContent, a.getAttribute('href')]);
    expect(links).toEqual([
      ['Job #41 output', '/jobs?job=41'],
      ['Job #42 output', '/jobs?job=42'],
    ]);

    // The change's job ends well on the server: the next read shows the verify step running.
    stored = run({
      ...CHANGE_RUNS,
      state_rev: 5,
      steps: [
        CHANGE_RUNS.steps[0],
        step('change', 'Change', { ...PASSED, job_id: 42, commit: true }),
        step('verify', 'Post-check', { state: 'queued', job_id: 44 }),
        step('rollback', 'Rollback', { state: 'skipped' }),
      ],
    });
    await settle(RUN_REFETCH_MS);
    expect(shown()).toEqual({ check: 'Passed', change: 'Passed', verify: 'Running', rollback: 'Skipped' });
    expect(stepRow('verify').querySelector('a')?.getAttribute('href')).toBe('/jobs?job=44');

    // The run ends: the page says so and asks no more.
    stored = run({
      ...stored,
      state: 'success',
      state_rev: 6,
      can_cancel: false,
      finished_at: '2026-12-30T10:30:00+00:00',
      steps: stored.steps.map((s) => (s.key === 'verify' ? { ...s, ...PASSED } : s)),
    });
    await settle(RUN_REFETCH_MS);
    expect(shown()).toEqual({ check: 'Passed', change: 'Passed', verify: 'Passed', rollback: 'Skipped' });
    expect(host.querySelector('h2')?.textContent).toContain('Succeeded');
    expect(host.textContent).not.toContain('This page updates on its own');
    expect(buttons()).not.toContain('Cancel Run');
    const asked = reads('/api/workflow-runs/7');
    await settle(RUN_REFETCH_MS * 5);
    expect(reads('/api/workflow-runs/7')).toBe(asked);
  });

  it('runs a failed run again from its failed step and follows it from there', async () => {
    stored = CHANGE_FAILED;
    await show(<WorkflowRunPage runId={7} />);
    expect(shown()).toEqual({ check: 'Passed', change: 'Failed', verify: 'Skipped', rollback: 'Passed' });
    // Offered on the step that failed only.
    expect(buttons()).toEqual(['Run Again from This Step']);
    expect(stepRow('change').querySelector('button')).toBeTruthy();

    const again = run({
      ...CHANGE_FAILED,
      state: 'running',
      state_rev: 10,
      finished_at: null,
      can_cancel: true,
      steps: [
        CHANGE_FAILED.steps[0],
        step('change', 'Change', { state: 'queued', job_id: 45, attempt: 2, commit: true }),
        step('verify', 'Post-check'),
        step('rollback', 'Rollback', { attempt: 2 }),
      ],
    });
    answer = () => {
      stored = again;
      return { status: 200, body: again };
    };
    await click(button('Run Again from This Step'));

    // Asked first, in words that name the step.
    expect(state.confirm).toHaveBeenCalledTimes(1);
    expect(state.confirm.mock.calls[0][0]).toMatchObject({ title: 'Run again from "Change"', confirmLabel: 'Run Again' });
    // Sent with the revision the page showed.
    expect(posts()).toEqual([{ method: 'POST', path: '/api/workflow-runs/7/steps/change/rerun', body: { state_rev: 9 } }]);
    // The earlier step keeps its result and its job; the failed one has a new job.
    expect(shown()).toEqual({ check: 'Passed', change: 'Running', verify: 'Waiting', rollback: 'Waiting' });
    expect(stepRow('check').querySelector('a')?.getAttribute('href')).toBe('/jobs?job=41');
    expect(stepRow('change').querySelector('a')?.getAttribute('href')).toBe('/jobs?job=45');
    expect(stepRow('change').textContent).toContain('Attempt 2');
    expect(buttons()).toEqual(['Cancel Run']);

    // The page follows the run again.
    stored = run({ ...again, state_rev: 11, steps: again.steps.map((s) => (s.key === 'change' ? { ...s, ...PASSED } : s)) });
    await settle(RUN_REFETCH_MS);
    expect(shown().change).toBe('Passed');
  });

  it('does not run again when the person says no', async () => {
    stored = CHANGE_FAILED;
    state.confirm.mockResolvedValue(false);
    await show(<WorkflowRunPage runId={7} />);
    await click(button('Run Again from This Step'));
    expect(posts()).toEqual([]);
    expect(shown().change).toBe('Failed');
  });

  it('shows why an action was refused and the run as it is now', async () => {
    await show(<WorkflowRunPage runId={7} />);
    const moved = run({ ...CHANGE_RUNS, state: 'cancelled', reason: 'cancelled', cancelled_by: 'operator-b', state_rev: 5, can_cancel: false });
    answer = () => {
      stored = moved;
      return { status: 409, body: { detail: { message: 'This run has moved on. Look at it as it is now.', run: moved } } };
    };
    await click(button('Cancel Run'));
    expect(posts()).toEqual([{ method: 'POST', path: '/api/workflow-runs/7/cancel', body: { state_rev: 4 } }]);
    expect(host.querySelector('[role="alert"]')?.textContent).toBe('This run has moved on. Look at it as it is now.');
    expect(host.querySelector('h2')?.textContent).toContain('Cancelled');
    expect(host.textContent).toContain('Cancelled by operator-b.');
    expect(buttons()).toEqual([]);
  });

  it('lets the starter choose on a held step', async () => {
    stored = run({
      state: 'held',
      can_cancel: true,
      steps: [
        step('check', 'Pre-check', {
          state: 'blocked',
          reason: 'maintenance_window',
          reason_text: "A maintenance window blocks changes to this step's devices now.",
          choices: ['retry', 'failed'],
        }),
      ],
    });
    await show(<WorkflowRunPage runId={7} />);
    expect(shown()).toEqual({ check: 'Held' });
    expect(stepRow('check').textContent).toContain('A maintenance window blocks changes');
    expect(buttons()).toEqual(['Cancel Run', 'Try Again', 'Continue as Failed']);
    await click(button('Try Again'));
    expect(posts()).toEqual([
      { method: 'POST', path: '/api/workflow-runs/7/steps/check/resolve', body: { state_rev: 4, choice: 'retry' } },
    ]);
  });

  it('lets an approver answer a step that waits, with a comment', async () => {
    state.auth = APPROVER;
    stored = run({
      steps: [
        step('check', 'Pre-check', { ...PASSED, job_id: 41 }),
        step('approve', 'Change board', {
          kind: 'approval',
          state: 'awaiting_approval',
          note: 'Check the pre-check output first.',
          deadline_utc: '2026-12-30T12:00:00+00:00',
          can_decide: true,
        }),
      ],
    });
    await show(<WorkflowRunPage runId={7} />);
    expect(shown().approve).toBe('Waiting for approval');
    expect(stepRow('approve').textContent).toContain('Check the pre-check output first.');
    // An approver who did not start the run decides; they cannot cancel it.
    expect(buttons()).toEqual(['Approve Step', 'Deny Step']);
    const comment = stepRow('approve').querySelector<HTMLInputElement>('input')!;
    expect(host.querySelector(`label[for="${comment.id}"]`)?.textContent).toBe('Comment (optional)');
    await setValue(comment, 'Pre-check is clean');
    await click(button('Approve Step'));
    expect(posts()).toEqual([
      { method: 'POST', path: '/api/workflow-runs/7/steps/approve/approve', body: { state_rev: 4, comment: 'Pre-check is clean' } },
    ]);
  });

  it('gives someone without the right no button, only the steps and their jobs', async () => {
    // The server offers this viewer nothing: they did not start the run and are no admin.
    state.auth = READER;
    stored = run({
      ...CHANGE_FAILED,
      steps: CHANGE_FAILED.steps.map((s) => ({ ...s, can_rerun: false })),
    });
    await show(<WorkflowRunPage runId={7} />);
    expect(shown()).toEqual({ check: 'Passed', change: 'Failed', verify: 'Skipped', rollback: 'Passed' });
    expect(buttons()).toEqual([]);
    expect(host.querySelectorAll('li[data-step] a')).toHaveLength(3);
    expect(posts()).toEqual([]);
  });

  it('hides cancel, the hold choices and run again from someone who lost Modify, whatever the run says', async () => {
    state.auth = READER;
    stored = run({
      state: 'held',
      can_cancel: true,
      steps: [
        step('check', 'Pre-check', { state: 'interrupted', reason: 'server_restart', choices: ['failed', 'succeeded'] }),
        step('change', 'Change', { state: 'failed', can_rerun: true }),
      ],
    });
    await show(<WorkflowRunPage runId={7} />);
    expect(buttons()).toEqual([]);
  });

  it('says so when the run cannot be read', async () => {
    await show(<WorkflowRunPage runId={8} />, workflowRunPath(8));
    expect(host.querySelector('li[data-step]')).toBeNull();
    expect(host.textContent).toContain('this run');
    expect(buttons()).not.toContain('Cancel Run');
  });
});

describe('workflow steps on the Approvals page', () => {
  const waiting: WorkflowApproval = {
    run_id: 7, state_rev: 12, workflow_name: 'Branch change', started_by: 'operator-a',
    step: 'review', step_name: 'Change board', note: 'Check the pre-check output first.',
    waiting_since: '2026-12-30T11:00:00+00:00', deadline_utc: '2026-12-30T12:00:00+00:00', host_count: 2,
    follows: [
      { step: 'apply', name: 'Apply change', on: 'success' },
      { step: 'undo', name: 'Rollback', on: 'failure' },
      { step: 'report', name: 'Report', on: 'always' },
    ],
  };

  async function openApprovals() {
    state.auth = { ...APPROVER, username: 'approver-b' };
    approvals = [waiting];
    await show(<Jobs />, '/approvals');
    // The real tab is loaded on demand.
    await act(async () => { await vi.dynamicImportSettled(); });
    await settle();
  }

  it.each(['Approve', 'Deny'])('lets a second user choose %s without Jobs Modify', async (choice) => {
    if (choice === 'Approve') jobApprovals = [{ id: 42, playbook_name: 'Backup', launched_by: 'operator-a' }];
    await openApprovals();
    const link = host.querySelector(`a[href="${workflowRunPath(7)}"]`)!;
    expect(link.textContent).toContain('Branch change');
    const card = link.closest('.card')!;
    expect(card.textContent).toContain('Change board');
    expect(card.textContent).toContain('operator-a');
    expect(card.textContent).toContain(waiting.note);
    expect(card.textContent).toContain(`Deadline: ${formatBackendDateTime(waiting.deadline_utc)}`);
    expect(card.textContent).toContain('If approved: Apply change');
    expect(card.textContent).toContain('If denied or timed out: Rollback');
    expect(card.textContent).toContain('Either way: Report');
    if (jobApprovals.length) expect(host.textContent).toContain('#42 Backup');

    const input = card.querySelector<HTMLInputElement>('input')!;
    await setValue(input, 'Reviewed the output');
    const action = Array.from(card.querySelectorAll('button')).find((b) => b.textContent?.trim() === choice)!;
    state.confirm.mockResolvedValueOnce(false);
    await click(action);
    expect(posts()).toEqual([]);
    expect(input.value).toBe('Reviewed the output');
    answer = () => {
      approvals = [];
      return { status: 200, body: run({ state_rev: 13 }) };
    };
    await click(action);
    expect(posts()).toEqual([{
      method: 'POST', path: `/api/workflow-runs/7/steps/review/${choice.toLowerCase()}`,
      body: { state_rev: 12, comment: 'Reviewed the output' },
    }]);
    expect(host.textContent).not.toContain(waiting.note);
    expect(host.textContent).toContain(jobApprovals.length ? '#42 Backup' : 'No jobs or workflow steps');
  });

  it('reports a competing decision and removes the step without retrying', async () => {
    await openApprovals();
    answer = () => {
      approvals = [];
      return { status: 409, body: { detail: { message: 'This run has moved on.' } } };
    };
    await click(button('Deny'));
    expect(posts()).toHaveLength(1);
    expect(state.alert).toHaveBeenCalledWith({ message: 'This run has moved on.', variant: 'error' });
    expect(host.textContent).toContain('No jobs or workflow steps');
  });
});

describe('the list of runs', () => {
  const ENDED: WorkflowRun = { ...CHANGE_FAILED, id: 6 };
  const OPEN: WorkflowRun = { ...CHANGE_RUNS, id: 7 };

  it('lists past and present runs, newest first, each a link to its page', async () => {
    listed = [OPEN, ENDED];
    await show(<WorkflowRunList />, '/job-workflows');
    const rows = Array.from(host.querySelectorAll('tbody tr')).map((tr) =>
      Array.from(tr.querySelectorAll('td')).slice(0, 4).map((td) => td.textContent?.trim()),
    );
    expect(rows).toEqual([
      ['Run 7', 'Branch VLAN change', 'Running', 'operator-a'],
      ['Run 6', 'Branch VLAN change', 'Failed', 'operator-a'],
    ]);
    expect(Array.from(host.querySelectorAll('tbody a')).map((a) => a.getAttribute('href'))).toEqual([
      '/job-workflows/runs/7',
      '/job-workflows/runs/6',
    ]);
    expect(host.textContent).toContain('kept as long as jobs are');
  });

  it('says so when there is no run to show', async () => {
    await show(<WorkflowRunList />, '/job-workflows');
    expect(host.querySelector('table')).toBeNull();
    expect(host.textContent).toContain('No workflow has been run yet');
  });

  it('opens the page of a run from its address, under the Workflows tab', async () => {
    expect(workflowRunIdFromPath('/job-workflows/runs/7')).toBe(7);
    expect(workflowRunIdFromPath('/job-workflows')).toBeNull();
    expect(workflowRunIdFromPath('/job-workflows/runs/x')).toBeNull();
    await show(<WorkflowsTab />);
    expect(shown().change).toBe('Running');
    expect(host.querySelector('a[href="/job-workflows"]')?.textContent).toContain('All workflows');
  });
});
