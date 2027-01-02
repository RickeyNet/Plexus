// @vitest-environment jsdom
// Job schedules driven like a person would: creating a weekly schedule from
// the Schedules tab, pausing one, and the page of a schedule whose latest
// start could not run.
import type { ReactNode } from 'react';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { CustomDataError } from '@/api/customData';
import type { JobSchedule, JobScheduleRun } from '@/api/jobSchedules';
import type { SavedJob } from '@/api/savedJobs';

import { SchedulesTab } from './SchedulesTab';
import {
  jobIdFromSearch,
  needsAttention,
  ruleErrors,
  rulePayload,
  ruleStateOf,
  ruleText,
  runResult,
  scheduleIdFromPath,
  scheduleRefusal,
} from './schedules';

const state = vi.hoisted(() => ({
  auth: {} as Record<string, unknown>,
  list: [] as unknown[],
  one: undefined as unknown,
  runs: [] as unknown[],
  savedJobs: [] as unknown[],
  workflows: [] as unknown[],
  create: vi.fn(),
  update: vi.fn(),
  preview: vi.fn(),
  pause: vi.fn(),
  resume: vi.fn(),
  remove: vi.fn(),
  launch: vi.fn(),
  confirm: vi.fn(),
  alert: vi.fn(),
}));

const query = (data: unknown) => ({
  isError: false,
  isPending: false,
  isFetching: false,
  data,
  error: null,
  refetch: async () => ({}),
});
const idle = { isPending: false, mutate: () => {}, mutateAsync: async () => ({}) };

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/jobSchedules', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/jobSchedules')>()),
  useJobSchedules: () => query(state.list),
  useJobSchedule: () => query(state.one),
  useJobScheduleRuns: () => query(state.runs),
  useScheduleChannels: () => query([{ id: 'ops-hook', name: 'Ops webhook', type: 'webhook', enabled: true }]),
  usePreviewJobSchedule: () => ({ ...idle, mutate: state.preview }),
  useCreateJobSchedule: () => ({ ...idle, mutate: state.create }),
  useUpdateJobSchedule: () => ({ ...idle, mutate: state.update }),
  usePauseJobSchedule: () => ({ ...idle, mutateAsync: state.pause }),
  useResumeJobSchedule: () => ({ ...idle, mutateAsync: state.resume }),
  useDeleteJobSchedule: () => ({ ...idle, mutateAsync: state.remove }),
}));
vi.mock('@/api/savedJobs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/savedJobs')>()),
  useSavedJobs: () => query(state.savedJobs),
  useLaunchSavedJob: () => ({ ...idle, mutateAsync: state.launch }),
}));
vi.mock('@/api/workflows', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/workflows')>()),
  useWorkflows: () => query(state.workflows),
}));
vi.mock('@/api/jobs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/jobs')>()),
  useJobCredentials: () => query([{ id: 3, name: 'ops-ssh', username: 'ops' }, { id: 5, name: 'lab-ssh', username: 'lab' }]),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: state.confirm, alert: state.alert }),
}));
// The real Modal portals and traps focus; render its title, body and footer in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children, footer }: { isOpen: boolean; title?: string; children: ReactNode; footer?: ReactNode }) =>
    isOpen ? (
      <div role="dialog">
        <h2>{title}</h2>
        {children}
        <div className="modal-footer">{footer}</div>
      </div>
    ) : null,
}));
// The job window has its own tests; here only whether it was opened matters.
vi.mock('./JobOutputModal', () => ({
  JobOutputModal: ({ jobId }: { jobId: number | null }) => (jobId != null ? <div data-testid="job-window">job {jobId}</div> : null),
}));

const SAVED: SavedJob = {
  id: 7,
  name: 'Branch config check',
  description: '',
  owner_name: 'operator-a',
  visibility: 'everyone',
  playbook_id: 4,
  playbook_name: 'config-check',
  inventory_group_id: 2,
  dynamic_group_id: null,
  target_name: 'branch-switches',
  host_ids: null,
  ad_hoc_ips: null,
  template_id: null,
  template_name: '',
  parameters: {},
  priority: 2,
  commit: false,
  prompt: { targets: false, template: false, priority: false, inputs: [] },
  version: 4,
  can_edit: false,
  problems: [],
  my_credential: { id: 3, name: 'ops-ssh' },
};
const ASKS: SavedJob = { ...SAVED, id: 8, name: 'Any VLAN push', prompt: { ...SAVED.prompt!, inputs: ['vlan'] } };

const WEEKLY: JobSchedule = {
  id: 31,
  name: 'Weekly branch check',
  creator_name: 'operator-b',
  saved_job_id: 7,
  saved_job_name: 'Branch config check',
  saved_job_version: 4,
  commit: false,
  time_zone: 'America/New_York',
  rule: { kind: 'weekly', weekdays: [1, 4], time: '06:30' },
  state: 'enabled',
  reason: '',
  revision: 1,
  next_due_utc: '2027-03-01T11:30:00+00:00',
  next_runs: [{ local: '2027-03-01T06:30', offset: '-05:00', utc: '2027-03-01T11:30:00Z' }],
  skipped: [],
  needs_review: false,
  problems: [],
  can_edit: true,
  credential: { id: 3, name: 'ops-ssh' },
  notify_channel_ids: [],
  notify_on_success: false,
  last_run: null,
};
const PAUSED: JobSchedule = { ...WEEKLY, state: 'paused', reason: 'paused_by_creator', revision: 2, next_due_utc: null, next_runs: [] };

const run = (over: Partial<JobScheduleRun>): JobScheduleRun => ({
  id: 1,
  due_utc: '2027-02-25T11:30:00+00:00',
  local: '2027-02-25T06:30',
  offset: '-05:00',
  decided_at: '2027-02-25T11:30:04+00:00',
  missed_from_utc: null,
  missed_to_utc: null,
  deadline_utc: null,
  outcome: 'started',
  reason: '',
  message: '',
  job_id: null,
  job_status: '',
  closed_at: null,
  ...over,
});
const REFUSED = run({
  id: 3,
  outcome: 'refused',
  reason: 'credential_deleted',
  message: 'Its credential was deleted',
});
const RAN = run({
  id: 2,
  due_utc: '2027-02-22T11:30:00+00:00',
  local: '2027-02-22T06:30',
  job_id: 88,
  job_status: 'success',
  closed_at: '2027-02-22T11:31:00+00:00',
});

const WRITER = { role: 'user', username: 'operator-b', feature_access: ['jobs', 'jobs.write'] };
const READER = { role: 'user', username: 'viewer', feature_access: ['jobs'] };

let root: Root;
let host: HTMLElement;

/** The control a label names. */
function byLabel<T extends HTMLElement>(text: string): T | null {
  const label = Array.from(host.querySelectorAll('label')).find((l) => (l.textContent ?? '').trim() === text);
  return label?.htmlFor ? (host.querySelector(`[id="${label.htmlFor}"]`) as T | null) : null;
}

/** The checkbox inside the label with this text. */
const tickBox = (text: string) =>
  Array.from(host.querySelectorAll('label')).find((l) => l.textContent?.trim() === text)!.querySelector('input')!;

const button = (text: string) => Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.trim() === text);

async function setValue(el: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

async function choose(el: HTMLSelectElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(el, value);
    el.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

async function submit() {
  await act(async () => {
    host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  });
}

/** Clicks, and lets what the click started (a question, then a request) settle. */
async function click(el: HTMLElement) {
  await act(async () => {
    el.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const renderAt = (path: string) =>
  act(async () =>
    root.render(
      <MemoryRouter initialEntries={[path]}>
        <SchedulesTab />
      </MemoryRouter>,
    ),
  );

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  state.auth = WRITER;
  state.list = [];
  state.one = undefined;
  state.runs = [];
  state.savedJobs = [SAVED, ASKS];
  state.workflows = [];
  for (const fn of [state.create, state.update, state.preview, state.pause, state.resume, state.remove, state.launch, state.alert]) fn.mockReset();
  state.pause.mockResolvedValue({});
  state.resume.mockResolvedValue({});
  state.remove.mockResolvedValue({ ok: true });
  state.confirm.mockReset().mockResolvedValue(true);
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('creating a weekly schedule', () => {
  async function openForm() {
    await renderAt('/job-schedules');
    await click(button('+ New Schedule')!);
    await setValue(byLabel<HTMLInputElement>('Name')!, 'Weekly branch check');
    await choose(byLabel<HTMLSelectElement>('Saved job or workflow')!, '7');
    await setValue(byLabel<HTMLInputElement>('Time zone')!, 'America/New_York');
    await choose(byLabel<HTMLSelectElement>('Repeats')!, 'weekly');
  }

  it('sends the saved job as it is now, the credential remembered for it, the zone and the ticked weekdays', async () => {
    await openForm();
    // The credential the saved job remembers for this user is offered without a choice.
    expect(byLabel<HTMLSelectElement>('Credential')!.value).toBe('3');
    await click(tickBox('Thursday'));
    await click(tickBox('Monday'));
    await setValue(byLabel<HTMLInputElement>('Time')!, '06:30');
    await click(tickBox('Ops webhook(webhook)'));
    await submit();

    expect(state.create).toHaveBeenCalledTimes(1);
    expect(state.create.mock.calls[0][0]).toEqual({
      name: 'Weekly branch check',
      saved_job_id: 7,
      saved_job_version: 4,
      credential_id: 3,
      time_zone: 'America/New_York',
      rule: { kind: 'weekly', weekdays: [1, 4], time: '06:30' },
      confirm_commit: false,
      notify_channel_ids: ['ops-hook'],
      notify_on_success: false,
    });
    // Saved: the dialog closes.
    await act(async () => (state.create.mock.calls[0][1] as { onSuccess: () => void }).onSuccess());
    expect(host.querySelector('[role="dialog"]')).toBeNull();
  });

  it('asks for a weekday before sending anything, and shows what the server refuses under its field', async () => {
    await openForm();
    await submit();
    expect(state.create).not.toHaveBeenCalled();
    expect(host.textContent).toContain('Tick at least one weekday');

    await click(tickBox('Monday'));
    await submit();
    expect(state.create).toHaveBeenCalledTimes(1);
    await act(async () =>
      (state.create.mock.calls[0][1] as { onError: (e: unknown) => void }).onError(
        new CustomDataError('The schedule is not valid.', 422, { time_zone: "The time zone 'America/New_York' is not available on this server." }),
      ),
    );
    expect(host.textContent).toContain('is not available on this server');
    expect(byLabel<HTMLInputElement>('Time zone')!.getAttribute('aria-invalid')).toBe('true');
    expect(host.querySelector('[role="dialog"]')).not.toBeNull();
  });

  it('does not offer a saved job that asks for a field at launch', async () => {
    await openForm();
    const options = Array.from(byLabel<HTMLSelectElement>('Saved job or workflow')!.options);
    expect(options.find((o) => o.value === '8')!.disabled).toBe(true);
    expect(options.find((o) => o.value === '7')!.disabled).toBe(false);
  });

  it('makes a schedule that commits wait for the tick that says it may', async () => {
    state.savedJobs = [{ ...SAVED, commit: true }];
    await openForm();
    await click(tickBox('Monday'));
    await submit();
    expect(state.create).not.toHaveBeenCalled();
    await click(tickBox('This schedule may commit changes to devices'));
    await submit();
    expect(state.create.mock.calls[0][0]).toMatchObject({ confirm_commit: true });
  });

  it('clears commit confirmation and uses the credential remembered for the newly selected saved job', async () => {
    state.savedJobs = [
      { ...SAVED, commit: true, my_credential: null },
      { ...SAVED, id: 9, name: 'Lab config push', commit: true, my_credential: { id: 5, name: 'lab-ssh' } },
    ];
    await openForm();
    const commitLabel = 'This schedule may commit changes to devices';
    await choose(byLabel<HTMLSelectElement>('Credential')!, '3');
    await click(tickBox(commitLabel));
    expect(byLabel<HTMLSelectElement>('Credential')!.value).toBe('3');
    expect(tickBox(commitLabel).checked).toBe(true);

    await choose(byLabel<HTMLSelectElement>('Saved job or workflow')!, '9');
    expect(tickBox(commitLabel).checked).toBe(false);
    expect(byLabel<HTMLSelectElement>('Credential')!.value).toBe('5');
  });
});

describe('a schedule of a workflow', () => {
  const ROLLOUT = { id: 12, name: 'Branch rollout', version: 3, can_start: true, saved_jobs: { change: { commit: true } } };
  const HOURLY: JobSchedule = {
    ...WEEKLY,
    id: 40,
    name: 'Hourly rollout',
    target_kind: 'workflow',
    saved_job_id: null,
    saved_job_name: '',
    saved_job_version: 0,
    workflow_id: 12,
    workflow_name: 'Branch rollout',
    workflow_version: 3,
    commit: true,
  };

  it('sends the workflow as it is now and waits for the tick when a step commits', async () => {
    state.workflows = [ROLLOUT];
    await renderAt('/job-schedules');
    await click(button('+ New Schedule')!);
    await setValue(byLabel<HTMLInputElement>('Name')!, 'Hourly rollout');
    await choose(byLabel<HTMLSelectElement>('Saved job or workflow')!, 'w:12');
    await choose(byLabel<HTMLSelectElement>('Credential')!, '5');
    await setValue(byLabel<HTMLInputElement>('Time zone')!, 'UTC');
    await choose(byLabel<HTMLSelectElement>('Repeats')!, 'hourly');
    await submit();
    expect(state.create).not.toHaveBeenCalled();
    expect(host.textContent).toContain('Tick this to let the schedule commit changes to devices');
  });

  it('names its workflow in the list, offers no Run Now and resumes with the workflow version', async () => {
    state.workflows = [{ ...ROLLOUT, version: 4 }];
    state.list = [{ ...HOURLY, state: 'paused', reason: 'paused_by_creator', revision: 2, next_due_utc: null, next_runs: [] }];
    state.confirm.mockResolvedValue(true);
    await renderAt('/job-schedules');
    expect(host.textContent).toContain('Workflow Branch rollout');
    expect(button('Run Now')).toBeUndefined();
    await click(button('Resume')!);
    expect(state.resume).toHaveBeenCalledWith({ id: 40, body: { revision: 2, workflow_version: 4, confirm_commit: true } });
  });

  it('links a start to its workflow run and says how the whole run ended', async () => {
    state.one = HOURLY;
    state.runs = [run({ id: 9, outcome: 'started', job_id: null, workflow_run_id: 77, job_status: 'failed' })];
    await renderAt('/job-schedules/40');
    const link = Array.from(host.querySelectorAll('a')).find((a) => a.textContent === 'Workflow run #77');
    expect(link?.getAttribute('href')).toBe('/job-workflows/runs/77');
    expect(host.textContent).toContain('Workflow');
    expect(host.textContent).not.toContain('Job #');
  });
});

describe('the list of schedules', () => {
  it('shows the next run, the last result and the owner', async () => {
    state.list = [{ ...WEEKLY, last_run: { ...REFUSED } }];
    await renderAt('/job-schedules');
    const text = host.textContent ?? '';
    expect(text).toContain('Every week on Monday and Thursday at 06:30 (America/New_York)');
    expect(text).toContain('Owner: operator-b');
    expect(text).toContain('Next run: 2027-03-01 06:30 (-05:00)');
    expect(text).toContain('Last result: Could not start');
    expect(host.querySelector('a[href="/job-schedules/31"]')!.textContent).toBe('Weekly branch check');
  });

  it('pauses a schedule, which then has no next run and can be resumed by its owner', async () => {
    state.list = [WEEKLY];
    await renderAt('/job-schedules');
    expect(button('Resume')).toBeUndefined();
    await click(button('Pause')!);
    expect(state.pause).toHaveBeenCalledWith(31);

    // The list as the server answers it after the pause.
    state.list = [PAUSED];
    await renderAt('/job-schedules');
    const text = host.textContent ?? '';
    expect(text).toContain('Paused');
    expect(text).toContain('Next run: none while paused');
    expect(text).toContain('Paused by its owner');
    expect(button('Pause')).toBeUndefined();

    await click(button('Resume')!);
    expect(state.confirm).toHaveBeenCalledTimes(1);
    expect(state.resume).toHaveBeenCalledWith({ id: 31, body: { revision: 2, saved_job_version: 4, confirm_commit: false } });
  });

  it('says why when the pause is refused', async () => {
    state.list = [WEEKLY];
    state.pause.mockRejectedValue(new Error('This schedule was deleted and cannot be changed'));
    await renderAt('/job-schedules');
    await click(button('Pause')!);
    expect(state.alert).toHaveBeenCalledWith(expect.objectContaining({ message: 'This schedule was deleted and cannot be changed' }));
  });

  it('runs a schedule now as an ordinary job and opens its window', async () => {
    state.list = [WEEKLY];
    state.launch.mockResolvedValue({ job_id: 91, saved_job_id: 7 });
    await renderAt('/job-schedules');
    await click(button('Run Now')!);
    expect(state.launch).toHaveBeenCalledWith({
      id: 7,
      body: { version: 4, commit: false, credential_id: 3, remember_credential: false },
    });
    expect(host.querySelector('[data-testid="job-window"]')!.textContent).toBe('job 91');
  });

  it("lets an admin pause or delete someone else's schedule, and nothing more", async () => {
    state.auth = { role: 'admin', username: 'root-admin', feature_access: [] };
    state.list = [{ ...WEEKLY, can_edit: false, credential: null }];
    await renderAt('/job-schedules');
    expect(button('Pause')).toBeDefined();
    expect(button('Delete')).toBeDefined();
    expect(button('Edit')).toBeUndefined();
    expect(button('Run Now')).toBeUndefined();
  });

  it('gives someone who may only read jobs no way to change a schedule', async () => {
    state.auth = READER;
    state.list = [WEEKLY];
    await renderAt('/job-schedules');
    expect(host.textContent).toContain('Weekly branch check');
    for (const label of ['+ New Schedule', 'Run Now', 'Pause', 'Edit', 'Delete']) expect(button(label)).toBeUndefined();
  });
});

describe('the page of a schedule', () => {
  it('lists a run that could not start with its reason and no job, beside one with a link to its job', async () => {
    state.one = { ...PAUSED, reason: 'credential_deleted', problems: [{ field: 'credential_id', message: 'Its credential was deleted' }] };
    state.runs = [REFUSED, RAN];
    await renderAt('/job-schedules/31');

    expect(host.textContent).toContain('Needs attention');
    const rows = Array.from(host.querySelectorAll('tbody tr'));
    expect(rows).toHaveLength(2);
    const [refused, ran] = rows.map((r) => Array.from(r.querySelectorAll('td')).map((td) => td.textContent ?? ''));
    expect(refused).toEqual(['2027-02-25 06:30 (-05:00)', 'Could not start', 'Its credential was deleted', 'No job']);
    expect(rows[0].querySelector('a')).toBeNull();
    expect(ran.slice(0, 2)).toEqual(['2027-02-22 06:30 (-05:00)', 'success']);
    const link = rows[1].querySelector('a')!;
    expect(link.getAttribute('href')).toBe('/jobs?job=88');
    expect(link.textContent).toBe('Job #88');
  });

  it('says so when no start has come due', async () => {
    state.one = WEEKLY;
    await renderAt('/job-schedules/31');
    expect(host.textContent).toContain('No start has come due yet.');
    expect(host.querySelector('a[href="/job-schedules"]')).not.toBeNull();
  });
});

describe('schedule helpers', () => {
  it('sends only the keys a kind takes', () => {
    const form = { ...ruleStateOf(null), kind: 'weekly' as const, weekdays: new Set([4, 1]), time: '06:30', expression: '0 9 * * *' };
    expect(rulePayload(form)).toEqual({ kind: 'weekly', weekdays: [1, 4], time: '06:30' });
    expect(rulePayload({ ...form, kind: 'hourly', minute: '15' })).toEqual({ kind: 'hourly', minute: 15 });
    expect(rulePayload({ ...form, kind: 'cron' })).toEqual({ kind: 'cron', expression: '0 9 * * *' });
    expect(ruleErrors({ ...form, kind: 'monthly', day: '32' })).toEqual({ day: 'Enter the day of the month, from 1 to 31' });
  });

  it('says a rule in words', () => {
    expect(ruleText({ kind: 'monthly', day: 22, time: '09:15' })).toBe('Every month on the 22nd at 09:15');
    expect(ruleText({ kind: 'once', date: '2027-03-01', time: '08:00' })).toBe('Once on 2027-03-01 at 08:00');
    expect(ruleText({ kind: 'weekly', weekdays: [0], time: '23:00' })).toBe('Every week on Sunday at 23:00');
  });

  it('tells a start that made no job from how its job ended', () => {
    expect(runResult({ outcome: 'missed', reason: 'seen_too_late', job_status: '' })).toEqual({ label: 'Missed', tone: 'warning' });
    expect(runResult({ outcome: 'skipped', reason: 'previous_run_active', job_status: '' }).label).toBe('Skipped');
    expect(runResult({ outcome: 'refused', reason: 'right_lost', job_status: '' })).toEqual({ label: 'Could not start', tone: 'danger' });
    // A job was made, then cancelled at the start deadline.
    expect(runResult({ outcome: 'started', reason: 'start_deadline_passed', job_status: 'cancelled' }).label).toBe('Could not start');
    expect(runResult({ outcome: 'started', reason: '', job_status: 'failed' })).toEqual({ label: 'failed', tone: 'danger' });
  });

  it('reads the schedule and the job a link names', () => {
    expect(scheduleIdFromPath('/job-schedules/31')).toBe(31);
    expect(scheduleIdFromPath('/job-schedules')).toBeNull();
    expect(scheduleIdFromPath('/job-schedules/new')).toBeNull();
    expect(jobIdFromSearch('?job=88')).toBe(88);
    expect(jobIdFromSearch('?job=abc')).toBeNull();
    expect(jobIdFromSearch('')).toBeNull();
  });

  it('knows which saved job cannot be scheduled and which pause needs its owner', () => {
    expect(scheduleRefusal(SAVED)).toBeNull();
    expect(scheduleRefusal(ASKS)).toContain('asks for a field at launch');
    expect(scheduleRefusal({ ...SAVED, ad_hoc_ips: ['192.0.2.10'] })).toContain('outside the inventory');
    expect(needsAttention(PAUSED)).toBe(false);
    expect(needsAttention({ ...PAUSED, reason: 'right_lost' })).toBe(true);
  });
});
