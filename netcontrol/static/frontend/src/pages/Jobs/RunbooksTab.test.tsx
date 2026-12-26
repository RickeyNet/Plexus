// @vitest-environment jsdom
// Delegator > Diagnosis, used like a person would: steps are added, moved and
// removed, and the server's refusals land on the step they name. The API hooks
// are mocked with invented data.
import type { ReactNode } from 'react';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import type { Runbook, RunbookBody, RunbookStep } from '@/api/diagnosis';

import { RunbooksTab } from './RunbooksTab';

type Sent = { id: number | null; version?: number; body: RunbookBody };

const state = vi.hoisted(() => ({
  runbooks: [] as unknown[],
  auth: {} as Record<string, unknown>,
  sent: [] as unknown[],
  refusal: null as Error | null,
  confirm: true,
  asked: 0,
}));

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/diagnosis', () => ({
  useRunbooks: () => ({ data: state.runbooks, error: null, isPending: false, refetch: () => {} }),
  useSaveRunbook: () => ({
    isPending: false,
    mutate: (vars: unknown, done: { onSuccess: () => void; onError: (e: Error) => void }) => {
      state.sent.push(vars);
      if (state.refusal) done.onError(state.refusal);
      else done.onSuccess();
    },
  }),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({
    confirm: async () => {
      state.asked += 1;
      return state.confirm;
    },
    alert: async () => {},
  }),
}));
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

const step = (label: string, over: Partial<RunbookStep> = {}): RunbookStep => ({
  kind: 'show',
  label,
  params: { commands: ['show version'] },
  on_pass: 'next',
  on_fail: 'next',
  on_not_read: 'next',
  ...over,
});

// As `apiRequest` throws it: the message begins with the status.
const refusal = (message: string, status = 400) =>
  new ApiError(status, { ok: false, error: { code: 'http_error', message } }, `${status} ${message}`);

const RUNBOOK: Runbook = {
  id: 7,
  version: 3,
  built_in: false,
  on_alerts: ['host_unreachable', 'Busy core'],
  created_by: 'someone',
  updated_at: '2026-12-20T10:00:00Z',
  name: 'Neighbor gone',
  description: 'Why a peer dropped',
  device_types: ['cisco_ios'],
  findings: { inconclusive: 'No single cause.', neighbor_lost: 'The neighbor is gone.' },
  default_finding: 'inconclusive',
  steps: [
    step('Alpha', { on_fail: 'step:3', on_not_read: 'finish:neighbor_lost' }),
    step('Bravo'),
    step('Charlie'),
  ],
};

let root: Root;
let host: HTMLElement;

beforeEach(async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  Object.assign(state, { runbooks: [RUNBOOK], auth: { role: 'admin' }, sent: [], refusal: null, confirm: true, asked: 0 });
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

const render = () => act(async () => root.render(<RunbooksTab />));

const button = (name: string) =>
  [...host.querySelectorAll('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent?.trim()) === name)!;
const click = (name: string) => act(async () => button(name).click());

const steps = () => [...host.querySelectorAll<HTMLFieldSetElement>('fieldset[aria-label^="Step "]')];

function control(scope: Element, label: string) {
  const found = [...scope.querySelectorAll('label')].find((l) => l.textContent === label)!;
  return host.querySelector<HTMLInputElement & HTMLSelectElement>(`[id="${found.htmlFor}"]`)!;
}

async function type(el: HTMLElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')!.set!.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
  });
}

const labels = () => steps().map((s) => control(s, 'Label').value);
const chosen = (index: number, label: string) => control(steps()[index], label).selectedOptions[0].textContent;
const sent = () => state.sent.at(-1) as Sent;

describe('the runbook list', () => {
  it('lists a runbook and saves it unchanged with the version it was opened at', async () => {
    await render();
    expect(host.textContent).toContain('Neighbor gone');
    expect(host.textContent).toContain('Cisco IOS');
    await click('Edit Neighbor gone');
    await click('Save Runbook');
    const { id, version, body } = sent();
    expect([id, version]).toEqual([7, 3]);
    expect(body.steps).toEqual(RUNBOOK.steps);
    expect(body.findings).toEqual(RUNBOOK.findings);
    expect(body.default_finding).toBe('inconclusive');
    expect(body.on_alerts).toEqual(RUNBOOK.on_alerts);
    expect(host.querySelector('[role="dialog"]')).toBeNull();
  });

  it('creates a runbook', async () => {
    state.runbooks = [];
    await render();
    await click('+ New Runbook');
    await type(control(host, 'Name'), 'Uplink down');
    const ios = [...host.querySelectorAll('label')].find((l) => l.textContent === 'Cisco IOS')!;
    await act(async () => ios.querySelector('input')!.click());
    await type(control(steps()[0], 'Label'), 'Version');
    await type(control(steps()[0], 'Show commands'), 'show version\n\n show clock ');
    await click('Create Runbook');
    expect(sent().id).toBeNull();
    expect(sent().body).toMatchObject({
      name: 'Uplink down',
      device_types: ['cisco_ios'],
      default_finding: 'inconclusive',
      steps: [{ kind: 'show', label: 'Version', params: { commands: ['show version', 'show clock'] }, on_pass: 'next' }],
    });
  });
});

describe('steps', () => {
  beforeEach(async () => {
    await render();
    await click('Edit Neighbor gone');
  });

  it('adds one at the end', async () => {
    await click('+ Add Step');
    await type(control(steps()[3], 'Label'), 'Delta');
    await type(control(steps()[3], 'What it does'), 'poll');
    await type(control(steps()[3], 'Value'), '80');
    await click('Save Runbook');
    expect(sent().body.steps.map((s) => s.label)).toEqual(['Alpha', 'Bravo', 'Charlie', 'Delta']);
    expect(sent().body.steps[3]).toMatchObject({ kind: 'poll', params: { metric: 'cpu_percent', operator: '>=', expected: 80 } });
  });

  it('stops at 15', async () => {
    for (let i = 3; i < 15; i += 1) await click('+ Add Step');
    expect(steps()).toHaveLength(15);
    expect(button('+ Add Step').disabled).toBe(true);
  });

  it('moves one, and a branch still leads to the same step', async () => {
    await click('Move step 3 up');
    expect(labels()).toEqual(['Alpha', 'Charlie', 'Bravo']);
    expect(chosen(0, 'If it fails')).toBe('Go to Step 2: Charlie');
    await click('Save Runbook');
    expect(sent().body.steps[0].on_fail).toBe('step:2');
  });

  it('shows a branch that now points backwards, and the refusal of it at its step', async () => {
    await click('Move step 1 down');
    await click('Move step 2 down');
    expect(labels()).toEqual(['Bravo', 'Charlie', 'Alpha']);
    expect(chosen(2, 'If it fails')).toBe('Step 2: Charlie (not a later step)');
    state.refusal = refusal("Step 3: 'step:2' must name a later step of this runbook");
    await click('Save Runbook');
    expect(sent().body.steps[2].on_fail).toBe('step:2');
    expect(steps()[2].querySelector('[role="alert"]')?.textContent).toContain('must name a later step');
  });

  it('removes one, and the other branches keep their steps', async () => {
    await click('Remove step 2');
    expect(labels()).toEqual(['Alpha', 'Charlie']);
    await click('Save Runbook');
    expect(sent().body.steps[0].on_fail).toBe('step:2');
  });

  it('does not send a branch to a removed step until another is chosen', async () => {
    await click('Remove step 3');
    expect(chosen(0, 'If it fails')).toBe('A removed step: choose again');
    await click('Save Runbook');
    expect(state.sent).toHaveLength(0);
    expect(steps()[0].querySelector('[role="alert"]')?.textContent).toContain('"If it fails" leads to something that was removed');
    await type(control(steps()[0], 'If it fails'), 'next');
    expect(steps()[0].querySelector('[role="alert"]')).toBeNull();
    await click('Save Runbook');
    expect(sent().body.steps[0].on_fail).toBe('next');
  });

  it('keeps a branch on its finding when the code is renamed, and asks again when it is removed', async () => {
    await type(control(host, 'Finding 2 code'), 'peer_down');
    await click('Save Runbook');
    expect(sent().body.steps[0].on_not_read).toBe('finish:peer_down');
    await click('Edit Neighbor gone');
    await click('Remove finding 2');
    expect(chosen(0, 'If it cannot be read')).toBe('A removed finding: choose again');
  });
});

describe('refusals', () => {
  beforeEach(async () => {
    await render();
    await click('Edit Neighbor gone');
  });

  it('shows one that names a step at that step and keeps what was typed', async () => {
    await type(control(steps()[1], 'Show commands'), 'reload');
    state.refusal = refusal("Step 2: 'reload' is not on the allow list of any device type of this runbook");
    await click('Save Runbook');
    expect(steps()[1].querySelector('[role="alert"]')?.textContent).toContain("'reload' is not on the allow list");
    expect(steps()[0].querySelector('[role="alert"]')).toBeNull();
    expect(host.textContent).toContain('Not saved. See step 2 below.');
    expect(control(steps()[1], 'Show commands').value).toBe('reload');
  });

  it('scrolls to the refused step, once for each refusal', async () => {
    const scrolled = vi.fn();
    Element.prototype.scrollIntoView = function scrollIntoView(this: Element) {
      scrolled(this.closest('fieldset[aria-label]')?.getAttribute('aria-label'));
    };
    state.refusal = refusal('Step 3: Name at least one show command');
    await click('Save Runbook');
    expect(scrolled.mock.calls).toEqual([['Step 3']]);
    await type(control(steps()[0], 'Label'), 'Alpha again');
    expect(scrolled).toHaveBeenCalledTimes(1);
    await click('Save Runbook');
    expect(scrolled).toHaveBeenCalledTimes(2);
  });

  it('shows one about the whole runbook above the form', async () => {
    state.refusal = refusal('This runbook was changed by someone else; open it again before saving');
    await click('Save Runbook');
    expect(host.querySelector('[role="alert"]')?.textContent).toBe('This runbook was changed by someone else; open it again before saving');
    expect(host.querySelector('[role="dialog"]')).not.toBeNull();
  });

  it('sends a blank value as none, not as 0', async () => {
    await type(control(steps()[1], 'What it does'), 'poll');
    await type(control(steps()[1], 'Value'), '');
    await click('Save Runbook');
    expect(sent().body.steps[1].params.expected).toBeNull();
  });

  it('asks before changes are thrown away', async () => {
    await click('Remove step 2');
    state.confirm = false;
    await click('Cancel');
    expect(host.querySelector('[role="dialog"]')).not.toBeNull();
    state.confirm = true;
    await click('Cancel');
    expect(host.querySelector('[role="dialog"]')).toBeNull();
    expect(state.sent).toHaveLength(0);
    expect(state.asked).toBe(2);
  });
});

describe('who may change what', () => {
  it.each([
    ['a user without Modify', { role: 'user', feature_access: ['jobs'] }, false],
    ['a user limited to read only', { role: 'user', feature_access: ['jobs', 'jobs.write'], object_scope: { read_only: true } }, false],
    ['anyone, on a built-in runbook', { role: 'admin' }, true],
  ])('lets %s only view', async (_who, auth, builtIn) => {
    state.auth = auth;
    state.runbooks = [{ ...RUNBOOK, built_in: builtIn }];
    await render();
    expect(button('Edit Neighbor gone')).toBeUndefined();
    expect(!!button('+ New Runbook')).toBe(builtIn);
    await click('View Neighbor gone');
    expect(labels()).toEqual(['Alpha', 'Bravo', 'Charlie']);
    expect(control(steps()[0], 'Label').matches(':disabled')).toBe(true);
    for (const name of ['Save Runbook', '+ Add Step', 'Remove step 1', 'Move step 1 down']) {
      expect(button(name)).toBeUndefined();
    }
    await click('Close');
    expect(host.querySelector('[role="dialog"]')).toBeNull();
  });
});

describe('copying a built-in runbook', () => {
  it('saves a new runbook with its steps, topics included', async () => {
    const show = step('Alpha', { params: { commands: [], topics: ['bgp', 'log'] } });
    state.runbooks = [{ ...RUNBOOK, built_in: true, steps: [show] }];
    await render();
    await click('Copy Neighbor gone');
    await click('Create Runbook');
    expect(sent().id).toBeNull();
    expect(sent().body.name).toBe('Neighbor gone (copy)');
    expect(sent().body.steps[0].params).toEqual({ commands: [], topics: ['bgp', 'log'] });
  });
});
