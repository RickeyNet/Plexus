// @vitest-environment jsdom
// The workflow editor driven like a person would: building the pre-check,
// change, post-check and rollback example step by step, a link that would
// close a circle, a problem the server finds shown at its step, and the
// workflow read by someone who may not change it, and a run started by hand.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { CustomDataError } from '@/api/customData';
import type { JobInputField } from '@/api/jobs';
import type { SavedJob, SavedJobDetail } from '@/api/savedJobs';
import type { Workflow, WorkflowGraph } from '@/api/workflows';

import { WorkflowEditor } from './WorkflowEditor';
import { WorkflowsTab } from './WorkflowsTab';
import { addLink, addStep, draftFromGraph, drawGraph, EMPTY_DRAFT, graphFromDraft, keyFromName, localProblems, removeStep } from './workflows';

const state = vi.hoisted(() => ({
  auth: {} as Record<string, unknown>,
  list: [] as unknown[],
  workflow: undefined as unknown,
  savedJobs: [] as unknown[],
  details: {} as Record<number, unknown>,
  validate: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
  preview: vi.fn(),
  start: vi.fn(),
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

vi.mock('@/api/auth', () => ({
  useAuthStatus: () => ({ data: state.auth }),
  useIsAdmin: () => state.auth.role === 'admin',
}));
vi.mock('@/api/workflows', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/workflows')>()),
  useWorkflows: () => query(state.list),
  useWorkflow: (id: number | null) => query(id == null ? undefined : state.workflow),
  useValidateWorkflow: () => ({ ...idle, mutateAsync: state.validate }),
  useCreateWorkflow: () => ({ ...idle, mutateAsync: state.create }),
  useUpdateWorkflow: () => ({ ...idle, mutateAsync: state.update }),
  useDeleteWorkflow: () => idle,
  previewWorkflow: state.preview,
  useStartWorkflow: () => ({ ...idle, mutate: state.start }),
  // The runs under the list have their own tests (WorkflowRun.test.tsx).
  useWorkflowRuns: () => query([]),
}));
vi.mock('@/api/savedJobs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/savedJobs')>()),
  useSavedJobs: (enabled = true) => query(enabled ? state.savedJobs : undefined),
  useSavedJob: (id: number | null) => query(id == null ? undefined : state.details[id]),
}));
vi.mock('@/api/jobs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/jobs')>()),
  useJobCredentials: () => query([{ id: 3, name: 'ops-ssh', username: 'ops' }]),
}));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => query([]),
}));
vi.mock('@/api/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/settings')>()),
  useAccessGroups: () => query([]),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: state.confirm, alert: async () => {} }),
}));

const VLAN_ID: JobInputField = { name: 'vlan_id', type: 'integer', label: 'VLAN ID', required: true, min: 2, max: 4094 };
const UPLINKS: JobInputField = { name: 'expected_uplinks', type: 'integer', label: 'Expected uplinks' };

function savedJob(id: number, name: string, commit: boolean, open: string[]): SavedJobDetail {
  return {
    id,
    name,
    description: '',
    owner_name: 'operator-a',
    visibility: 'everyone',
    playbook_id: id,
    playbook_name: name,
    inventory_group_id: 2,
    dynamic_group_id: null,
    target_name: 'branch-switches',
    host_ids: null,
    ad_hoc_ips: null,
    template_id: null,
    template_name: '',
    parameters: {},
    priority: 2,
    commit,
    prompt: { targets: false, template: false, priority: false, inputs: open },
    version: 1,
    can_edit: false,
    problems: [],
    my_credential: null,
    input_schema: [VLAN_ID, UPLINKS],
  };
}

const JOBS = [
  savedJob(11, 'Check VLAN is free', false, ['vlan_id']),
  savedJob(12, 'Add VLAN', true, ['vlan_id']),
  savedJob(13, 'Check VLAN is up', false, ['vlan_id', 'expected_uplinks']),
  savedJob(14, 'Remove VLAN', true, ['vlan_id']),
];

const FROM_INPUT = { vlan_id: { from: 'input', name: 'vlan_id' } } as const;
const jobStep = (key: string, name: string, saved_job_id: number) =>
  ({ key, name, kind: 'job', needs: 'any', saved_job_id, inputs: { ...FROM_INPUT }, partial_ok: false }) as const;

// The example of the workflow design: the change follows a good pre-check,
// and the rollback follows a failed change or a failed post-check.
const EXAMPLE: WorkflowGraph = {
  format: 1,
  steps: [
    jobStep('pre_check', 'Pre-check', 11),
    jobStep('change', 'Change', 12),
    jobStep('post_check', 'Post-check', 13),
    jobStep('rollback', 'Rollback', 14),
  ],
  links: [
    { from: 'pre_check', to: 'change', on: 'success' },
    { from: 'change', to: 'post_check', on: 'success' },
    { from: 'post_check', to: 'rollback', on: 'failure' },
    { from: 'change', to: 'rollback', on: 'failure' },
  ],
};
const EXAMPLE_INPUTS = [{ name: 'vlan_id', type: 'integer', label: 'vlan_id', help: '', required: false, min: 2, max: 4094 }];

const STORED: Workflow = {
  id: 5,
  name: 'Branch VLAN change',
  description: '',
  owner_name: 'operator-b',
  visibility: 'groups',
  graph: EXAMPLE,
  inputs_schema: EXAMPLE_INPUTS as JobInputField[],
  exclusive: true,
  max_run_minutes: 1440,
  notify_channel_ids: [],
  version: 3,
  can_edit: true,
  can_start: true,
  problems: [],
  saved_jobs: {
    pre_check: { id: 11, name: 'Check VLAN is free', playbook_name: '', target_name: '', commit: false, version: 1, outputs: { uplink_count: 'integer' }, my_credential: null },
    change: { id: 12, name: 'Add VLAN', playbook_name: '', target_name: '', commit: true, version: 1, outputs: {}, my_credential: null },
    post_check: { id: 13, name: 'Check VLAN is up', playbook_name: '', target_name: '', commit: false, version: 1, outputs: {}, my_credential: null },
    rollback: { id: 14, name: 'Remove VLAN', playbook_name: '', target_name: '', commit: true, version: 1, outputs: {}, my_credential: null },
  },
  access_group_ids: [4],
};

const WRITER = { role: 'user', username: 'operator-b', feature_access: ['jobs', 'jobs.write'] };
const READER = { role: 'user', username: 'viewer', feature_access: ['jobs'] };
const VALID = { valid: true, fields: {}, errors: [], warnings: [] };

let root: Root;
let container: HTMLElement;
let host: HTMLElement;

/** The control a label names. */
function byLabel<T extends HTMLElement>(text: string): T {
  const label = Array.from(host.querySelectorAll('label')).find((l) => (l.textContent ?? '').trim() === text);
  if (!label?.htmlFor) throw new Error(`no control labelled "${text}"`);
  return host.querySelector(`[id="${label.htmlFor}"]`) as T;
}

const button = (text: string) => {
  const found = Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.trim() === text);
  if (!found) throw new Error(`no button "${text}"`);
  return found;
};
/** A step in the drawing, by the id the editor gave it (`s1` is the first step added). */
const node = (id: string) => host.querySelector<HTMLButtonElement>(`button[data-step="${id}"]`)!;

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
  expect(el.value).toBe(value);
}

async function click(el: HTMLElement) {
  await act(async () => el.click());
}

async function pressEscape(el: HTMLElement) {
  await act(async () => {
    el.focus();
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
  });
}

/** Submits the form and lets the check and the save, one after the other, finish. */
async function submit() {
  await act(async () => {
    host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function addJobStep(name: string, savedJobId: number) {
  await click(button('+ Add Job Step'));
  await setValue(byLabel<HTMLInputElement>('Step name'), name);
  await choose(byLabel<HTMLSelectElement>('Saved job'), String(savedJobId));
}

/** From the chosen step: "When" and "Next step", then Add Link. */
async function linkTo(target: string, on: string) {
  await choose(byLabel<HTMLSelectElement>('When'), on);
  await choose(byLabel<HTMLSelectElement>('Next step'), target);
  await click(button('Add Link'));
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  state.auth = WRITER;
  state.list = [];
  state.workflow = undefined;
  state.savedJobs = JOBS as SavedJob[];
  state.details = Object.fromEntries(JOBS.map((j) => [j.id, j]));
  state.validate.mockReset().mockResolvedValue(VALID);
  state.create.mockReset().mockResolvedValue({ id: 5, version: 1 });
  state.update.mockReset().mockResolvedValue({ id: 5, version: 4 });
  state.preview.mockReset().mockResolvedValue({
    confirmation: 'reviewed',
    plans: {
      change: {
        task: 'Change', credential: 'ops-ssh', commit: true, run_from: 'central',
        targets: [{ id: 7, hostname: 'branch', ip_address: '192.0.2.7', site: 'Central', port: null }],
      },
    },
  });
  state.start.mockReset();
  state.confirm.mockReset().mockResolvedValue(true);
  // Include the real Modal's portal and document-level Escape handling.
  host = document.body;
  container = host.appendChild(document.createElement('div'));
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('building a workflow in the editor', () => {
  it('moves focus between steps in the drawing with ArrowDown and ArrowUp', async () => {
    state.workflow = STORED;
    await act(async () => root.render(<WorkflowEditor mode="edit" workflowId={STORED.id} onClose={() => {}} />));
    const first = node('s1');
    const second = node('s2');
    first.focus();

    await act(async () => {
      first.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true }));
    });
    expect(document.activeElement).toBe(second);

    await act(async () => {
      second.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true, cancelable: true }));
    });
    expect(document.activeElement).toBe(first);
  });

  it.each(['Workflow name', 'Cancel Link'])('Escape from %s cancels only Pick in Drawing', async (control) => {
    const onClose = vi.fn();
    await act(async () => root.render(<WorkflowEditor mode="create" onClose={onClose} />));
    await setValue(byLabel<HTMLInputElement>('Workflow name'), 'Two steps');
    await addJobStep('Change', 12);
    await addJobStep('Rollback', 14);
    await click(button('Pick in Drawing'));
    expect(host.textContent).toContain('In the drawing, choose');

    const name = byLabel<HTMLInputElement>('Workflow name');
    await pressEscape(control === 'Workflow name' ? name : button('Cancel Link'));
    expect(host.textContent).not.toContain('In the drawing, choose');
    expect(host.querySelector('[role="dialog"]')?.contains(name)).toBe(true);
    expect(name.value).toBe('Two steps');
    expect(onClose).not.toHaveBeenCalled();
    expect(state.confirm).not.toHaveBeenCalled();

    // With the pick over, Escape once again offers to discard the draft.
    await pressEscape(name);
    expect(state.confirm).toHaveBeenCalledWith(expect.objectContaining({ title: 'Discard changes' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('builds the pre-check, change, post-check and rollback example and saves it', async () => {
    const onClose = vi.fn();
    await act(async () => root.render(<WorkflowEditor mode="create" onClose={onClose} />));
    await setValue(byLabel<HTMLInputElement>('Workflow name'), 'Branch VLAN change');

    // The one input asked at the start.
    await click(button('Add field'));
    await setValue(byLabel<HTMLInputElement>('Name'), 'vlan_id');
    await choose(byLabel<HTMLSelectElement>('Type'), 'integer');
    await setValue(byLabel<HTMLInputElement>('Min value'), '2');
    await setValue(byLabel<HTMLInputElement>('Max value'), '4094');

    // Four steps; each takes the VLAN from the workflow's input.
    for (const [name, id] of [['Pre-check', 11], ['Change', 12], ['Post-check', 13], ['Rollback', 14]] as const) {
      await addJobStep(name, id);
      await choose(byLabel<HTMLSelectElement>('VLAN ID'), 'input:vlan_id');
    }
    expect(byLabel<HTMLInputElement>('Key').value).toBe('rollback');

    // The links, each from its step's panel.
    await click(node('s1'));
    await linkTo('s2', 'success');
    await click(node('s2'));
    await linkTo('s3', 'success');
    await click(node('s3'));
    await linkTo('s4', 'failure');
    await click(node('s2'));
    await linkTo('s4', 'failure');

    // The same in words, for a screen too narrow for the drawing.
    expect(host.textContent).toContain('Then on success: Post-check; on failure: Rollback.');
    // The rollback has two steps before it and says when it runs.
    await click(node('s4'));
    expect(byLabel<HTMLSelectElement>('It runs when').value).toBe('any');

    await submit();
    const sent = { graph: EXAMPLE, inputs_schema: EXAMPLE_INPUTS };
    expect(state.validate).toHaveBeenCalledTimes(1);
    expect(state.validate.mock.calls[0][0]).toEqual(sent);
    expect(state.create).toHaveBeenCalledTimes(1);
    expect(state.create.mock.calls[0][0]).toEqual({
      ...sent,
      name: 'Branch VLAN change',
      description: '',
      exclusive: true,
      max_run_minutes: 1440,
      visibility: 'private',
      access_group_ids: [],
    });
    expect(onClose).toHaveBeenCalled();
  });

  it.each([
    { list: 'ok', outcome: 'finished' },
    { list: 'failed', outcome: 'failed' },
  ])('saves and reopens the pre-check output and the devices Change $outcome on', async ({ list, outcome }) => {
    state.workflow = STORED;
    await act(async () => root.render(<WorkflowEditor mode="edit" workflowId={5} onClose={() => {}} />));
    await click(node('s3'));
    await choose(byLabel<HTMLSelectElement>('Expected uplinks'), 'step:s1:uplink_count');
    const devices = byLabel<HTMLSelectElement>('Devices');
    expect(devices.value).toBe('');
    expect(devices.textContent).not.toContain('Rollback');
    await choose(devices, `${list === 'ok' ? 'failed' : 'ok'}:s2`);
    await choose(devices, `${list}:s2`);
    expect(devices.selectedOptions[0].textContent).toBe(`Only those Change ${outcome} on`);
    await submit();

    expect(state.update).toHaveBeenCalledTimes(1);
    const { id, body } = state.update.mock.calls[0][0];
    expect(id).toBe(5);
    expect(body.version).toBe(3);
    expect(body.graph.steps[2].devices).toEqual({ step: 'change', list });
    expect(body.graph.steps[2].inputs).toEqual({
      ...FROM_INPUT,
      expected_uplinks: { from: 'step', step: 'pre_check', output: 'uplink_count' },
    });
    expect(body.graph.links).toEqual(EXAMPLE.links);
    // The groups an admin chose stay, though this user cannot list them.
    expect(body.visibility).toBe('groups');
    expect(body.access_group_ids).toEqual([4]);

    state.workflow = { ...STORED, graph: body.graph, version: 4 };
    await act(async () => root.render(<WorkflowEditor key="reopened" mode="edit" workflowId={5} onClose={() => {}} />));
    await click(node('s3'));
    expect(byLabel<HTMLSelectElement>('Devices').value).toBe(`${list}:s2`);
    expect(byLabel<HTMLSelectElement>('Expected uplinks').value).toBe('step:s1:uplink_count');
  });

  it('adds an approval step between two steps', async () => {
    await act(async () => root.render(<WorkflowEditor mode="create" onClose={() => {}} />));
    await setValue(byLabel<HTMLInputElement>('Workflow name'), 'Approved change');
    await addJobStep('Pre-check', 11);
    await click(button('+ Add Approval Step'));
    await setValue(byLabel<HTMLInputElement>('Step name'), 'Approve change');
    await setValue(byLabel<HTMLInputElement>('Time limit (minutes)'), '60');
    await addJobStep('Change', 12);
    await click(node('s1'));
    await linkTo('s2', 'success');
    await click(node('s2'));
    await linkTo('s3', 'success');
    await submit();

    const { graph } = state.create.mock.calls[0][0];
    expect(graph.steps[1]).toEqual({
      key: 'approve_change',
      name: 'Approve change',
      kind: 'approval',
      needs: 'any',
      timeout_minutes: 60,
      access_group_ids: [],
      note: '',
    });
    expect(graph.links).toEqual([
      { from: 'pre_check', to: 'approve_change', on: 'success' },
      { from: 'approve_change', to: 'change', on: 'success' },
    ]);
  });
});

describe('a link that would close a circle', () => {
  async function twoLinkedSteps() {
    await act(async () => root.render(<WorkflowEditor mode="create" onClose={() => {}} />));
    await setValue(byLabel<HTMLInputElement>('Workflow name'), 'Two steps');
    await addJobStep('Change', 12);
    await addJobStep('Rollback', 14);
    await click(node('s1'));
    await linkTo('s2', 'failure');
  }

  it('is refused from the panel with the reason, and never sent', async () => {
    await twoLinkedSteps();
    await click(node('s2'));
    await linkTo('s1', 'always');
    expect(host.textContent).toContain('Link not added');
    expect(host.textContent).toContain("'Change' cannot follow 'Rollback'");
    expect(host.textContent).toContain('would form a circle');

    await submit();
    expect(state.create.mock.calls[0][0].graph.links).toEqual([{ from: 'change', to: 'rollback', on: 'failure' }]);
  });

  it('is refused when the next step is picked in the drawing, and Escape ends the picking', async () => {
    await twoLinkedSteps();
    await click(node('s2'));
    await click(button('Pick in Drawing'));
    expect(host.textContent).toContain('choose the step that follows Rollback on success');
    await click(node('s1'));
    expect(host.textContent).toContain('would form a circle');
    expect(host.textContent).not.toContain('In the drawing, choose');

    // Escape leaves the picking and nothing else.
    await click(button('Pick in Drawing'));
    await pressEscape(node('s1'));
    expect(host.textContent).not.toContain('In the drawing, choose');
    await click(node('s1'));
    expect(node('s1').getAttribute('aria-pressed')).toBe('true');
    expect(host.textContent).toContain('Then on failure: Rollback.');
  });

  it('is refused by the model, as is a step that follows itself', () => {
    const draft = draftFromGraph(EXAMPLE);
    const back = addLink(draft, 's4', 's1', 'success');
    expect('refused' in back && back.refused).toContain('would form a circle');
    const self = addLink(draft, 's2', 's2', 'always');
    expect('refused' in self && self.refused).toContain('cannot follow itself');
    // A second link between the same two steps changes the first.
    const again = addLink(draft, 's1', 's2', 'always');
    expect('draft' in again && again.draft.links).toHaveLength(4);
    expect('draft' in again && again.draft.links[0]).toEqual({ from: 's1', to: 's2', on: 'always' });
  });
});

describe('a problem is shown at its step before saving', () => {
  it('marks a step without a saved job and asks the server nothing', async () => {
    await act(async () => root.render(<WorkflowEditor mode="create" onClose={() => {}} />));
    await setValue(byLabel<HTMLInputElement>('Workflow name'), 'Half done');
    await click(button('+ Add Job Step'));
    expect(node('s1').getAttribute('aria-label')).toContain('1 problem');
    expect(host.textContent).toContain('Choose a saved job.');
    await submit();
    expect(state.validate).not.toHaveBeenCalled();
    expect(state.create).not.toHaveBeenCalled();
    expect(host.textContent).toContain('Not saved.');
  });

  it("shows the server's finding at the step it names and does not save", async () => {
    state.validate.mockResolvedValue({
      valid: false,
      fields: {},
      errors: [{ step: 'change', code: 'saved_job_problem', message: "Step 'change': you cannot launch its saved job as stored." }],
      warnings: [],
    });
    await act(async () => root.render(<WorkflowEditor mode="create" onClose={() => {}} />));
    await setValue(byLabel<HTMLInputElement>('Workflow name'), 'Refused');
    await addJobStep('Pre-check', 11);
    await addJobStep('Change', 12);
    await click(node('s1'));
    await linkTo('s2', 'success');
    await submit();

    expect(state.create).not.toHaveBeenCalled();
    expect(node('s2').getAttribute('aria-label')).toBe('Job step Change, 1 problem');
    expect(node('s1').getAttribute('aria-label')).toBe('Job step Pre-check');
    // The editor moved to the step and shows the reason there.
    expect(node('s2').getAttribute('aria-pressed')).toBe('true');
    expect(host.querySelector('section[aria-label="Step Change"]')!.textContent).toContain('you cannot launch its saved job as stored');
  });

  it('checks without saving, and says when someone else changed the workflow', async () => {
    state.workflow = STORED;
    await act(async () => root.render(<WorkflowEditor mode="edit" workflowId={5} onClose={() => {}} />));
    await click(button('Check Workflow'));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(state.validate).toHaveBeenCalledTimes(1);
    expect(state.update).not.toHaveBeenCalled();
    expect(host.textContent).toContain('No problems found');

    state.update.mockRejectedValue(new CustomDataError('Someone changed this workflow. Load the new version.', 409));
    await submit();
    expect(host.textContent).toContain('Someone changed this workflow.');
    expect(button('Load the new version')).toBeTruthy();
  });
});

describe('reading a workflow', () => {
  it('shows the steps in the drawing and in words to someone who may not change it', async () => {
    state.auth = READER;
    state.list = [{ ...STORED, can_edit: false, access_group_ids: undefined }];
    state.workflow = state.list[0];
    await act(async () => root.render(<MemoryRouter initialEntries={['/job-workflows']}><WorkflowsTab /></MemoryRouter>));
    expect(host.textContent).toContain('Branch VLAN change');
    expect(host.textContent).toContain('4 steps');
    expect(Array.from(host.querySelectorAll('button')).map((b) => b.textContent?.trim())).toEqual(['View']);

    await click(button('View'));
    expect(host.querySelectorAll('button[data-step]')).toHaveLength(4);
    const words = Array.from(host.querySelectorAll('ol > li')).map((li) => li.textContent);
    expect(words).toEqual([
      'Pre-check (Check VLAN is free). Then on success: Change.',
      'Change (Add VLAN). Then on success: Post-check; on failure: Rollback.',
      'Post-check (Check VLAN is up). Then on failure: Rollback.',
      'Rollback (Remove VLAN). Nothing follows.',
    ]);
    // Nothing to change it with.
    for (const text of ['+ Add Job Step', 'Add Link', 'Remove Step', 'Save Changes']) {
      expect(Array.from(host.querySelectorAll('button')).some((b) => b.textContent?.trim() === text)).toBe(false);
    }
    // A step can still be opened to read it.
    await click(node('s4'));
    expect(host.querySelector('section[aria-label="Step Rollback"]')!.textContent).toContain('After Change, on failure');
  });
});

describe('starting a workflow by hand', () => {
  const open = async () => {
    await act(async () => root.render(<MemoryRouter initialEntries={['/job-workflows']}><WorkflowsTab /></MemoryRouter>));
    await click(button('Start'));
  };

  it('reviews Central devices after the commit tick and sends the confirmed version', async () => {
    state.list = [STORED];
    await open();
    expect(host.querySelector('[role="dialog"]')?.getAttribute('aria-label')).toBe('Start Workflow: Branch VLAN change');

    // A step commits: nothing is sent until the tick says it may.
    await submit();
    expect(state.preview).not.toHaveBeenCalled();
    expect(state.start).not.toHaveBeenCalled();
    expect(host.textContent).toContain('Tick this to let the run commit changes to devices');

    await setValue(byLabel<HTMLInputElement>('vlan_id'), '120');
    await choose(byLabel<HTMLSelectElement>('Your credential'), '3');
    await click(host.querySelector<HTMLInputElement>('[role="dialog"] input[type="checkbox"]')!);
    await submit();
    expect(state.confirm).toHaveBeenCalledWith(expect.objectContaining({
      message: expect.stringContaining('Central: #7 branch (192.0.2.7)'),
    }));
    expect(state.start).toHaveBeenCalledTimes(1);
    expect(state.start.mock.calls[0][0]).toEqual({
      id: 5,
      body: { version: 3, inputs: { vlan_id: 120 }, commit_confirmed: true, credential_id: 3, confirmation: 'reviewed' },
    });
  });

  it('shows why the server refused the start and keeps the dialog open', async () => {
    state.list = [{ ...STORED, saved_jobs: {} }];
    state.preview.mockRejectedValue(
      new CustomDataError('This workflow commits changes to devices. Confirm that this run may commit.', 422, {
        commit_confirmed: 'Confirm Start and commit.',
      }),
    );
    await open();
    await submit();
    expect(host.textContent).toContain('The run was not started: This workflow commits changes to devices.');
    // The tick the dialog could not know about is now asked for.
    expect(host.textContent).toContain('This run may commit changes to devices');
    expect(host.querySelector('[role="dialog"]')).not.toBeNull();
  });

  it('offers no Start to someone who may only read, or for a workflow that cannot be started as it is', async () => {
    state.list = [{ ...STORED, can_start: false, problems: [{ step: 'change', code: 'saved_job', message: 'Step change: its saved job was deleted.' }] }];
    await act(async () => root.render(<MemoryRouter initialEntries={['/job-workflows']}><WorkflowsTab /></MemoryRouter>));
    expect(Array.from(host.querySelectorAll('button')).some((b) => b.textContent?.trim() === 'Start')).toBe(false);
  });
});

describe('the workflow model', () => {
  it('reads a stored graph and writes the same graph back', () => {
    expect(graphFromDraft(draftFromGraph(EXAMPLE))).toEqual(EXAMPLE);
    expect(draftFromGraph(null)).toEqual(EMPTY_DRAFT);
  });

  it('draws every link pointing down the page', () => {
    const drawing = drawGraph(draftFromGraph(EXAMPLE));
    const y = Object.fromEntries(drawing.steps.map((d) => [d.step.key, d.y]));
    expect(y.pre_check).toBeLessThan(y.change);
    expect(y.change).toBeLessThan(y.post_check);
    // The rollback sits below both steps that lead to it.
    expect(y.post_check).toBeLessThan(y.rollback);
    expect(drawing.links.every((l) => l.y1 < l.y2)).toBe(true);
    expect(drawing.steps.map((d) => d.step.key)).toEqual(['pre_check', 'change', 'post_check', 'rollback']);
  });

  it('makes a key from a name and keeps keys apart', () => {
    expect(keyFromName('Pre-check')).toBe('pre_check');
    expect(keyFromName('2nd change')).toBe('step_2nd_change');
    expect(keyFromName('  ')).toBe('step');
    const one = addStep(EMPTY_DRAFT, 'job');
    const two = addStep(one.draft, 'job');
    expect(two.draft.steps.map((s) => s.key)).toEqual(['step_1', 'step_2']);
    expect(localProblems(two.draft)[two.id]).toEqual(['Choose a saved job.']);
  });

  it('removes a step with its links and what other steps took from it', () => {
    const draft = draftFromGraph({
      ...EXAMPLE,
      steps: EXAMPLE.steps.map((s) =>
        s.key === 'rollback' ? { ...s, devices: { step: 'change', list: 'failed' as const } } : s,
      ),
    });
    const left = graphFromDraft(removeStep(draft, 's2'));
    expect(left.steps.map((s) => s.key)).toEqual(['pre_check', 'post_check', 'rollback']);
    expect(left.links).toEqual([{ from: 'post_check', to: 'rollback', on: 'failure' }]);
    expect(left.steps[2]).not.toHaveProperty('devices');
  });
});
