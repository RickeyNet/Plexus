// @vitest-environment jsdom
// "Diagnosis" on a device and an alert page, used like a person would. The API
// hooks are mocked with invented data.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { DiagnosisRunDetail, DiagnosisRunStep, DiagnosisStart, Runbook } from '@/api/diagnosis';

import { DeviceDiagnosis } from './DeviceDiagnosis';

const state = vi.hoisted(() => ({
  auth: {} as Record<string, unknown>,
  runbooks: [] as unknown[],
  runs: [] as unknown[],
  alertRuns: [] as unknown[],
  listedType: undefined as string | undefined,
  sent: [] as unknown[],
  answer: null as unknown,
  cancelled: [] as number[],
  pathRead: [] as unknown[],
  outputRead: [] as unknown[],
}));

vi.mock('@/api/commandRuns', () => ({
  useCommandRunOutput: (runId: number, runHostId: number) => {
    state.outputRead.push([runId, runHostId]);
    return {
      data: {
        error: '',
        secrets_masked: false,
        outputs: [{ command: 'show ip bgp summary', status: 'ok', output: 'Neighbor 192.0.2.9 Idle', error: '', truncated: false }],
      },
      isError: false,
    };
  },
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/diagnosis', () => ({
  useRunbooks: () => ({ data: state.runbooks, isError: false }),
  useDiagnosisRuns: () => ({ data: state.runs, isError: false }),
  useAlertDiagnosisRuns: (alertId?: number) => ({
    data: alertId == null ? undefined : (state.alertRuns as { alert_id: number }[]).filter((r) => r.alert_id === alertId),
  }),
  useDiagnosisRun: (id: number) => ({
    data: ([...state.runs, ...state.alertRuns] as { id: number }[]).find((r) => r.id === id),
    isError: false,
  }),
  useStartDiagnosis: () => ({
    isPending: false,
    error: null,
    reset: () => {},
    mutate: (body: unknown, done: { onSuccess: (run: unknown) => void }) => {
      state.sent.push(body);
      if (state.answer) done.onSuccess(state.answer);
    },
  }),
  useCancelDiagnosis: () => ({ isPending: false, error: null, mutate: (id: number) => state.cancelled.push(id) }),
}));
vi.mock('@/api/deviceDetail', () => ({
  useHostHealth: () => ({ data: { device_type: state.listedType }, isLoading: false }),
}));
vi.mock('@/api/serviceMonitoring', () => ({
  usePathTests: () => ({
    data: { path_tests: [{ id: 4, name: 'To data centre', host_id: 7 }] },
    isError: false,
  }),
  usePathTestRun: (testId: number, runId: number) => {
    state.pathRead.push([testId, runId]);
    return {
      data: {
        id: runId,
        started_at: '2026-01-02 02:59:00',
        status: 'unreached',
        rtt_ms: null,
        // As the server scopes it: the second hop's host is not the reader's.
        hops: [
          { ttl: 1, address: '192.0.2.1', host_id: 7, hostname: 'edge-a', rtt_ms: 1.2, loss_pct: 0 },
          { ttl: 2, address: '198.51.100.2', host_id: null, hostname: null, rtt_ms: 3.4, loss_pct: 0 },
        ],
      },
      isError: false,
      error: null,
    };
  },
}));
vi.mock('@/api/jobs', () => ({ useJobCredentials: () => ({ data: [{ id: 5, name: 'Lab login' }], isError: false }) }));

const RUNBOOK: Runbook = {
  id: 3,
  version: 1,
  built_in: false,
  on_alerts: [],
  created_by: 'someone',
  updated_at: '2026-01-02 03:00:00',
  name: 'Neighbor gone',
  description: '',
  device_types: ['cisco_ios'],
  findings: {},
  default_finding: '',
  steps: [{ kind: 'show', label: 'Read it', params: {}, on_pass: 'next', on_fail: 'next', on_not_read: 'next' }],
};

const step = (position: number, over: Partial<DiagnosisRunStep> = {}): DiagnosisRunStep => ({
  position,
  kind: 'ping',
  label: `Look ${position}`,
  result: '',
  summary: '',
  command_run_id: null,
  command_run_host_id: null,
  path_run_id: null,
  started_at: null,
  ...over,
});

const run = (id: number, over: Partial<DiagnosisRunDetail> = {}): DiagnosisRunDetail => ({
  id,
  runbook_id: 3,
  runbook_name: 'Neighbor gone',
  host_id: 7,
  alert_id: null,
  path_test_id: null,
  started_by: 'alex',
  status: 'finished',
  finding_code: 'ok',
  finding_text: 'Nothing was found.',
  created_at: '2026-01-02 03:00:00',
  finished_at: '2026-01-02 03:01:00',
  steps: [step(1, { result: 'pass', summary: 'The device answered' })],
  ...over,
});

const RUNNING = run(9, {
  status: 'running',
  finding_code: '',
  finding_text: '',
  finished_at: null,
  steps: [
    step(1, { result: 'pass', summary: 'The device answered' }),
    step(2, { started_at: '2026-01-02 03:00:05' }),
    step(3),
  ],
});

let root: Root;
let host: HTMLElement;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  Object.assign(state, {
    auth: { username: 'alex', feature_access: ['jobs', 'jobs.write', 'monitoring'] },
    runbooks: [RUNBOOK],
    runs: [],
    alertRuns: [],
    listedType: 'cisco_ios',
    sent: [],
    answer: null,
    cancelled: [],
    pathRead: [],
    outputRead: [],
  });
  host = document.createElement('div');
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const show = (alertId?: number, deviceType?: string) =>
  act(() => root.render(<DeviceDiagnosis hostId={7} deviceType={deviceType} alertId={alertId} />));
const shown = () => host.querySelector('[aria-label="Diagnosis run"]');
const results = () => [...host.querySelectorAll('[aria-label="Diagnosis steps"] .badge')].map((b) => b.textContent);
const button = (name: string) =>
  [...host.querySelectorAll('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent) === name);
const click = (name: string) => act(() => button(name)!.click());

describe('DeviceDiagnosis', () => {
  it('fills in the steps of a running run, then puts the finding on top', () => {
    state.runs = [RUNNING];
    show();
    expect(results()).toEqual(['Passed', 'Running', 'Waiting']);
    expect(shown()!.textContent).toContain('The finding appears here when it ends.');

    state.runs = [run(9, { finding_text: 'The neighbor is gone.' })];
    show();
    expect(results()).toEqual(['Passed']);
    expect(shown()!.querySelector('.callout-success')!.textContent).toContain('The neighbor is gone.');
    expect(shown()!.firstElementChild!.querySelector('.callout')).not.toBeNull();
  });

  it('marks a run with a failed step', () => {
    state.runs = [run(1, { finding_text: 'The link is down.', steps: [step(1, { result: 'fail', summary: '0 of 3 pings' })] })];
    show();
    expect(results()).toEqual(['Failed']);
    expect(shown()!.querySelector('.callout-danger')!.textContent).toContain('The link is down.');
    expect(shown()!.textContent).toContain('0 of 3 pings');
  });

  it('marks a run with a step that was not read, and the skipped ones', () => {
    state.runs = [run(1, { steps: [step(1, { result: 'not_read', summary: 'No sign-in' }), step(2, { result: 'skipped' })] })];
    show();
    expect(results()).toEqual(['Not read', 'Skipped']);
    expect(shown()!.querySelector('.callout-warning')).not.toBeNull();
  });

  it('lets a user who may not run commands read runs but not start or cancel them', () => {
    state.auth = { username: 'alex', feature_access: ['jobs'] };
    state.runs = [RUNNING];
    show();
    expect(results()).toEqual(['Passed', 'Running', 'Waiting']);
    expect(button('Run Diagnosis')).toBeUndefined();
    expect(button('Cancel Run')).toBeUndefined();
    expect(host.querySelector('select')).toBeNull();
    expect(host.textContent).toContain('running a runbook needs Modify on jobs');
  });

  it('is not there without the jobs feature', () => {
    state.auth = { feature_access: ['monitoring'] };
    show();
    expect(host.innerHTML).toBe('');
  });

  it('starts the runbook for the alert, and says whose run was joined', () => {
    state.answer = { ...RUNNING, started_by: 'sam', joined: true };
    show(11);
    state.runs = [{ ...RUNNING, started_by: 'sam' }];
    click('Run Diagnosis');
    expect(state.sent).toEqual([{ runbook_id: 3, host_id: 7, alert_id: 11 } satisfies DiagnosisStart]);
    expect(shown()!.textContent).toContain('sam had already started this runbook');
    // Only its starter or an admin may cancel it.
    expect(button('Cancel Run')).toBeUndefined();
  });

  it('shows a run a restart cut off as interrupted, not as a clean finding', () => {
    state.runs = [run(1, { status: 'interrupted', finding_text: 'Plexus was stopped.', steps: [step(1, { result: 'not_read' })] })];
    show();
    expect(shown()!.textContent).toContain('Interrupted');
    expect(shown()!.querySelector('.callout-warning')!.textContent).toContain('Plexus was stopped.');
    expect(button('Run Diagnosis')!.disabled).toBe(false);
  });

  it('lets its starter cancel a running run', () => {
    state.runs = [RUNNING];
    show();
    click('Cancel Run');
    expect(state.cancelled).toEqual([9]);
  });

  it('asks for the path test a runbook checks', () => {
    state.runbooks = [{ ...RUNBOOK, steps: [{ ...RUNBOOK.steps[0]!, kind: 'path' }] }];
    show();
    expect(button('Run Diagnosis')!.disabled).toBe(true);
    const select = host.querySelectorAll('select')[1]!;
    act(() => {
      select.value = '4';
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    click('Run Diagnosis');
    expect(state.sent).toEqual([{ runbook_id: 3, host_id: 7, path_test_id: 4 }]);
  });

  it('shows the stored hops a path step read, to a monitoring user only', () => {
    state.runs = [run(1, { path_test_id: 4, steps: [step(1, { kind: 'path', result: 'fail', path_run_id: 21 })] })];
    const render = () =>
      act(() => root.render(<MemoryRouter><DeviceDiagnosis hostId={7} deviceType="cisco_ios" /></MemoryRouter>));
    render();
    click('View path of Look 1');
    expect(state.pathRead[0]).toEqual([4, 21]);
    const rows = [...document.querySelectorAll('[aria-label="Hops"] tbody tr')].map((r) =>
      [...r.querySelectorAll('td')].slice(0, 3).map((c) => c.textContent),
    );
    expect(rows).toEqual([['1', '192.0.2.1', 'edge-a'], ['2', '198.51.100.2', '-']]);

    state.auth = { username: 'alex', feature_access: ['jobs'] };
    act(() => root.unmount());
    root = createRoot(host);
    render();
    expect(button('View path of Look 1')).toBeUndefined();
  });

  it('opens the output of an ended show step, and offers none while the step runs', () => {
    const ran = { kind: 'show', command_run_id: 31, command_run_host_id: 44, started_at: '2026-01-02 03:00:05' } as const;
    state.runs = [{ ...RUNNING, steps: [step(1, ran)] }];
    show();
    expect(results()).toEqual(['Running']);
    expect(button('View output of Look 1')).toBeUndefined();

    state.runs = [run(9, { steps: [step(1, { ...ran, result: 'pass' })] })];
    show();
    expect(state.outputRead).toEqual([]);
    click('View output of Look 1');
    expect(state.outputRead[0]).toEqual([31, 44]);
    expect(document.querySelector('[role="dialog"]')!.textContent).toContain('Neighbor 192.0.2.9 Idle');
  });

  it('shows earlier runs, and on an alert page no other run as its finding', () => {
    state.runs = [run(2, { finding_text: 'Newer finding.' }), run(1, { finding_text: 'Older finding.' })];
    show(11);
    expect(shown()).toBeNull();
    click('View Neighbor gone run of ' + host.querySelector('tbody td')!.firstChild!.textContent);
    expect(shown()!.textContent).toContain('Newer finding.');
  });

  it('keeps a watched run on screen when it ends on an alert page', () => {
    state.runs = [RUNNING];
    show(11);
    state.runs = [run(9)];
    show(11);
    expect(shown()!.textContent).toContain('Nothing was found.');
  });

  it('shows on the alert why a run was not made, and prefers a finding over it', () => {
    const skipped = run(5, { alert_id: 11, started_by: '', status: 'skipped', finding_text: 'Not run: too many alerts at once.', steps: [step(1, { result: 'skipped' })] });
    state.runs = [skipped];
    show(11);
    expect(shown()?.textContent).toContain('Not run: too many alerts at once.');
    expect(shown()?.textContent).toContain('when the alert was raised');

    // Older than the device's newest runs: asked for by alert.
    state.alertRuns = [run(2, { alert_id: 11, started_by: '', finding_text: 'The link is down.' })];
    act(() => root.unmount());
    root = createRoot(host);
    show(11);
    expect(shown()?.textContent).toContain('The link is down.');
  });

  it('offers only the runbooks that fit the device', () => {
    state.listedType = undefined;
    show(undefined, 'arista_eos');
    expect(host.textContent).toContain('No diagnosis runbook is for this device type.');
    expect(host.textContent).toContain('No diagnosis has been run on this device yet.');
    show(undefined, 'cisco_ios');
    expect(button('Run Diagnosis')).toBeDefined();
  });
});
