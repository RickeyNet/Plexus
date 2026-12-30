// @vitest-environment jsdom
// Saved jobs driven like a person would: saving a job from its window's
// dialog, launching a saved job that leaves one input open, and the Saved
// Jobs tab as a user who may only read jobs.
import type { ReactNode } from 'react';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { CustomDataError } from '@/api/customData';
import type { Job, JobInputField } from '@/api/jobs';
import type { SavedJob, SavedJobDetail } from '@/api/savedJobs';

import { SavedJobFromJobModal } from './SavedJobFromJobModal';
import { SavedJobLaunchModal } from './SavedJobLaunchModal';
import { SavedJobsTab } from './SavedJobsTab';
import { launchesInOneStep, openInputsPayload, savedJobTargetLabel, targetsPayload, targetsStateOf } from './savedJobs';

const state = vi.hoisted(() => ({
  auth: {} as Record<string, unknown>,
  list: [] as unknown[],
  detail: undefined as unknown,
  playbooks: [] as unknown[],
  create: vi.fn(),
  launch: vi.fn(),
  launchAsync: vi.fn(),
  confirm: vi.fn(),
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
vi.mock('@/api/savedJobs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/savedJobs')>()),
  useSavedJobs: () => query(state.list),
  useSavedJob: () => query(state.detail),
  useCreateSavedJob: () => ({ ...idle, mutate: state.create }),
  useUpdateSavedJob: () => idle,
  useDeleteSavedJob: () => idle,
  useLaunchSavedJob: () => ({ ...idle, mutate: state.launch, mutateAsync: state.launchAsync }),
}));
vi.mock('@/api/jobs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/jobs')>()),
  usePlaybooks: () => query(state.playbooks),
  useJobCredentials: () => query([{ id: 3, name: 'ops-ssh', username: 'ops' }, { id: 5, name: 'lab-ssh', username: 'lab' }]),
  useTemplates: () => query([]),
  useSecretVariables: () => query([]),
}));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => query([]),
}));
vi.mock('@/api/dynamicGroups', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/dynamicGroups')>()),
  useDynamicGroups: () => query([]),
}));
vi.mock('@/api/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/settings')>()),
  useAccessGroups: () => query([]),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: state.confirm, alert: async () => {} }),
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

const VLAN: JobInputField = { name: 'vlan', type: 'integer', label: 'VLAN', required: true, min: 1, max: 4094 };
const NOTE: JobInputField = { name: 'note', type: 'string', label: 'Port note' };
const PLAYBOOK = { id: 4, name: 'vlan-push', filename: 'vlan_push.py', type: 'python', input_schema: [VLAN, NOTE] };

const SAVED: SavedJob = {
  id: 7,
  name: 'Branch VLAN push',
  description: 'Adds a VLAN to the branch switches',
  owner_name: 'operator-a',
  visibility: 'everyone',
  playbook_id: 4,
  playbook_name: 'vlan-push',
  inventory_group_id: 2,
  dynamic_group_id: null,
  target_name: 'branch-switches',
  host_ids: null,
  ad_hoc_ips: null,
  template_id: null,
  template_name: '',
  parameters: { vlan: 120, note: 'access ports' },
  priority: 2,
  commit: false,
  prompt: { targets: false, template: false, priority: false, inputs: [] },
  version: 4,
  can_edit: false,
  problems: [],
  my_credential: { id: 3, name: 'ops-ssh' },
};
const ASKS_VLAN: SavedJob = { ...SAVED, id: 8, name: 'Any VLAN push', prompt: { ...SAVED.prompt!, inputs: ['vlan'] } };
const detailOf = (job: SavedJob): SavedJobDetail => ({ ...job, input_schema: [VLAN, NOTE] });

const WRITER = { role: 'user', username: 'operator-b', feature_access: ['jobs', 'jobs.write'] };
const READER = { role: 'user', username: 'viewer', feature_access: ['jobs'] };

let root: Root;
let host: HTMLElement;

/** The control a label names; a required field's label ends in " *". */
function byLabel<T extends HTMLElement>(text: string): T | null {
  const label = Array.from(host.querySelectorAll('label')).find((l) => (l.textContent ?? '').trim().replace(/\s*\*$/, '') === text);
  return label?.htmlFor ? (host.querySelector(`[id="${label.htmlFor}"]`) as T | null) : null;
}

/** The checkbox inside the label with this text. */
const tickBox = (text: string) =>
  Array.from(host.querySelectorAll('label')).find((l) => l.textContent?.trim() === text)!.querySelector('input')!;

const buttons = (text: string) => Array.from(host.querySelectorAll('button')).filter((b) => b.textContent?.trim() === text);

async function setValue(el: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

async function submit() {
  await act(async () => {
    host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  });
}

async function click(el: HTMLElement) {
  await act(async () => el.click());
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  state.auth = WRITER;
  state.list = [];
  state.detail = undefined;
  state.playbooks = [PLAYBOOK];
  state.create.mockReset();
  state.launch.mockReset();
  state.launchAsync.mockReset();
  state.confirm.mockReset().mockResolvedValue(true);
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('saving a job as a saved job', () => {
  const RUNNING: Job = {
    id: 52,
    playbook_id: 4,
    playbook_name: 'vlan-push',
    group_name: 'branch-switches',
    status: 'running',
    dry_run: true,
    launched_by: 'operator-b',
    parameters: '{"vlan": 120}',
  };

  it('sends the job, the name, and the input ticked to be asked at launch', async () => {
    const onSaved = vi.fn();
    const onClose = vi.fn();
    await act(async () => root.render(<SavedJobFromJobModal job={RUNNING} onClose={onClose} onSaved={onSaved} />));
    expect(host.textContent).toContain("task 'vlan-push' on Group: branch-switches, as a dry run, with vlan=120");
    await setValue(byLabel<HTMLInputElement>('Name')!, 'Branch VLAN push');
    await click(tickBox('Input: VLAN'));
    await submit();

    expect(state.create).toHaveBeenCalledTimes(1);
    expect(state.create.mock.calls[0][0]).toEqual({
      from_job_id: 52,
      name: 'Branch VLAN push',
      description: '',
      commit: false,
      prompt: { targets: false, template: false, priority: false, inputs: ['vlan'] },
      visibility: 'private',
      access_group_ids: [],
    });
    // No task, targets, inputs or credential: the server copies them from the job.
    await act(async () => (state.create.mock.calls[0][1] as { onSuccess: () => void }).onSuccess());
    expect(onSaved).toHaveBeenCalledWith('Branch VLAN push');
    expect(onClose).toHaveBeenCalled();
  });

  it('keeps a live job a commit, and asks for a name before sending anything', async () => {
    await act(async () => root.render(<SavedJobFromJobModal job={{ ...RUNNING, status: 'success', dry_run: false }} onClose={() => {}} onSaved={() => {}} />));
    await submit();
    expect(state.create).not.toHaveBeenCalled();
    expect(host.textContent).toContain('Enter a name');
    await setValue(byLabel<HTMLInputElement>('Name')!, 'Live VLAN push');
    await submit();
    expect(state.create.mock.calls[0][0]).toMatchObject({ from_job_id: 52, name: 'Live VLAN push', commit: true });
  });

  it('shows a name the server refuses under the name field', async () => {
    await act(async () => root.render(<SavedJobFromJobModal job={RUNNING} onClose={() => {}} onSaved={() => {}} />));
    await setValue(byLabel<HTMLInputElement>('Name')!, 'Branch VLAN push');
    await submit();
    await act(async () =>
      (state.create.mock.calls[0][1] as { onError: (e: unknown) => void }).onError(
        new CustomDataError('The saved job is not valid.', 422, { name: 'You already have a saved job with this name.' }),
      ),
    );
    expect(host.textContent).toContain('You already have a saved job with this name.');
    expect(byLabel<HTMLInputElement>('Name')!.getAttribute('aria-invalid')).toBe('true');
  });
});

describe('launching a saved job with an open field', () => {
  beforeEach(() => {
    state.detail = detailOf(ASKS_VLAN);
  });

  const renderLaunch = (onLaunched = vi.fn(), onClose = vi.fn()) =>
    act(async () => root.render(<SavedJobLaunchModal savedJobId={8} onClose={onClose} onLaunched={onLaunched} />));

  it('asks only for the open input, filled in, and shows the rest as text', async () => {
    await renderLaunch();
    expect(byLabel<HTMLInputElement>('VLAN')!.value).toBe('120');
    // Fixed: shown, with no control to change it.
    expect(byLabel('Port note')).toBeNull();
    expect(byLabel('Run on')).toBeNull();
    expect(byLabel('Priority')).toBeNull();
    expect(byLabel('Instructions')).toBeNull();
    const fixed = host.querySelector('dl')!.textContent ?? '';
    expect(fixed).toContain('Port noteaccess ports');
    expect(fixed).toContain('TargetsGroup branch-switches');
    expect(fixed).toContain('PriorityNormal');
    // The credential is always the launcher's own choice.
    expect(byLabel<HTMLSelectElement>('Your credential')!.options[0].textContent).toBe('ops-ssh (remembered for this saved job)');
  });

  it('sends the version and the open input only, as a dry run', async () => {
    const onLaunched = vi.fn();
    await renderLaunch(onLaunched);
    await setValue(byLabel<HTMLInputElement>('VLAN')!, '130');
    await submit();
    expect(state.launch).toHaveBeenCalledTimes(1);
    expect(state.launch.mock.calls[0][0]).toEqual({ id: 8, body: { version: 4, commit: false, inputs: { vlan: 130 } } });
    await act(async () => (state.launch.mock.calls[0][1] as { onSuccess: (r: unknown) => void }).onSuccess({ job_id: 61 }));
    expect(onLaunched).toHaveBeenCalledWith(61);
  });

  it('refuses an empty required open input without calling the server', async () => {
    await renderLaunch();
    await setValue(byLabel<HTMLInputElement>('VLAN')!, '');
    await submit();
    expect(state.launch).not.toHaveBeenCalled();
    expect(byLabel<HTMLInputElement>('VLAN')!.getAttribute('aria-invalid')).toBe('true');
  });

  it('asks before a commit and sends nothing when the answer is no', async () => {
    await renderLaunch();
    state.confirm.mockResolvedValueOnce(false);
    await click(buttons('Run and commit')[0]);
    expect(state.confirm).toHaveBeenCalledTimes(1);
    expect(state.launch).not.toHaveBeenCalled();
    await click(buttons('Run and commit')[0]);
    expect(state.launch.mock.calls[0][0]).toEqual({ id: 8, body: { version: 4, commit: true, inputs: { vlan: 120 } } });
  });

  it('stops the launch when something a fixed field points to is gone', async () => {
    state.detail = { ...detailOf(ASKS_VLAN), problems: [{ field: 'targets', message: "Its target group 'branch-switches' was deleted" }] };
    await renderLaunch();
    expect(host.textContent).toContain("Its target group 'branch-switches' was deleted");
    expect(host.textContent).toContain('Ask its owner or an admin to repair it.');
    expect(buttons('Run dry-run')[0].disabled).toBe(true);
    await submit();
    expect(state.launch).not.toHaveBeenCalled();
  });
});

describe('Saved Jobs tab', () => {
  const OWN: SavedJob = { ...SAVED, id: 9, name: 'My audit', owner_name: 'operator-b', visibility: 'private', can_edit: true };

  beforeEach(() => {
    state.list = [SAVED, ASKS_VLAN, OWN];
  });

  it('lists the saved jobs for a read-only user with nothing to change or launch', async () => {
    state.auth = READER;
    await act(async () => root.render(<SavedJobsTab />));
    for (const name of ['Branch VLAN push', 'Any VLAN push', 'My audit']) expect(host.textContent).toContain(name);
    expect(host.textContent).toContain('Asks 1 field at launch');
    expect(host.querySelectorAll('button')).toHaveLength(0);
  });

  it('offers a user with modify access Launch and Copy, and Edit and Delete only on their own', async () => {
    await act(async () => root.render(<SavedJobsTab />));
    expect(buttons('+ New Saved Job')).toHaveLength(1);
    expect(buttons('Launch')).toHaveLength(3);
    expect(buttons('Copy')).toHaveLength(3);
    expect(buttons('Edit')).toHaveLength(1);
    expect(buttons('Delete')).toHaveLength(1);
  });

  it('launches in one step when nothing is asked, and opens the dialog when a field is open', async () => {
    state.launchAsync.mockResolvedValue({ job_id: 77, saved_job_id: 7 });
    await act(async () => root.render(<SavedJobsTab />));
    // Sorted by name: Any VLAN push, Branch VLAN push, My audit.
    await click(buttons('Launch')[1]);
    expect(state.launchAsync).toHaveBeenCalledWith({ id: 7, body: { version: 4 } });
    expect(host.querySelector('[data-testid="job-window"]')!.textContent).toBe('job 77');
    expect(host.querySelector('[role="dialog"]')).toBeNull();

    state.detail = detailOf(ASKS_VLAN);
    await click(buttons('Launch')[0]);
    expect(state.launchAsync).toHaveBeenCalledTimes(1);
    expect(host.querySelector('[role="dialog"] h2')!.textContent).toBe('Launch Any VLAN push');
  });
});

describe('saved job helpers', () => {
  it('needs the dialog for a commit, an open field, an unknown credential or a problem', () => {
    expect(launchesInOneStep(SAVED)).toBe(true);
    expect(launchesInOneStep({ ...SAVED, commit: true })).toBe(false);
    expect(launchesInOneStep(ASKS_VLAN)).toBe(false);
    expect(launchesInOneStep({ ...SAVED, my_credential: null })).toBe(false);
    expect(launchesInOneStep({ ...SAVED, problems: [{ field: 'targets', message: 'gone' }] })).toBe(false);
  });

  it('sends an emptied open input as null so the stored value is not used', () => {
    expect(openInputsPayload([VLAN, NOTE], { vlan: '130', note: '' })).toEqual({ vlan: 130, note: null });
  });

  it('keeps one inventory target and the ad-hoc addresses', () => {
    expect(targetsPayload(targetsStateOf({ inventory_group_id: 2, ad_hoc_ips: ['192.0.2.50'] }))).toEqual({
      inventory_group_id: 2,
      ad_hoc_ips: ['192.0.2.50'],
    });
    expect(targetsPayload(targetsStateOf({ host_ids: [4, 5] }))).toEqual({ host_ids: [4, 5] });
    expect(targetsPayload({ ...targetsStateOf({ host_ids: [4] }), mode: 'dynamic', dynamicGroupId: '6' })).toEqual({ dynamic_group_id: 6 });
    expect(savedJobTargetLabel({ ...SAVED, inventory_group_id: null, host_ids: [4, 5], ad_hoc_ips: ['192.0.2.50'] })).toBe(
      '2 chosen hosts and 1 ad-hoc address',
    );
  });
});
