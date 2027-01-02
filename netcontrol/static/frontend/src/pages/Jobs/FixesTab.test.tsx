// @vitest-environment jsdom
// Exercise the real form, review controls and HTTP payloads with an in-memory query cache.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { FixProposal } from '@/api/fixProposals';

import { FixesTab } from './FixesTab';
import { FixReviewList, ProposedFix } from './ProposedFix';

const state = vi.hoisted(() => ({
  features: [] as string[], role: 'user', confirm: vi.fn(), alert: vi.fn(),
}));
vi.mock('@/api/auth', async original => ({
  ...await original<typeof import('@/api/auth')>(),
  useAuthStatus: () => ({ data: { username: 'operator', role: state.role, feature_access: state.features } }),
}));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => state }));

const verification = { check: 'netflow_export', success: 'exporting' };
const proposal: FixProposal = {
  id: 31, revision: 5, host_id: 7, hostname: 'edge-lab', alert_id: 19, run_id: null, if_name: null,
  gate: { warning: 'Outside the window', ack: 'reviewed-window' }, metric: 'if_in_rate_bps', finding_code: null,
  observed_at: '2026-01-02 03:00:00', expires_at: '2026-01-02 03:15:00', rule_name: 'Lab export',
  requester: 'requester', saved_job_id: 9, job_name: 'Start export', job_version: 2,
  inputs: { device_id: 7, collector_ip: '192.0.2.8' }, verification, require_change_window: false,
  dry_run: ['ip flow-export destination 192.0.2.8 2055'],
};
const definition = {
  name: 'Restore export', inventory_group_id: 3, device_types: ['cisco_ios'],
  saved_job_id: 9, saved_job_version: 2, input_bindings: { device_id: 'host_id' },
  approver_group_ids: [4, 8], verification, require_change_window: true,
  trigger: { kind: 'alert', alert_type: 'threshold', metric: 'if_in_rate_bps', minimum_severity: 'critical', alert_rule_id: 11 },
};
const rule = { ...definition, id: 17, revision: 6, stored_enabled: true, enabled: true, owner_name: 'operator', problem: null };
const blocked = { ...rule, enabled: false, problem: 'Alert rule is disabled' };
let client: QueryClient;
let root: Root;
let host: HTMLElement;
let writes: { path: string; method?: string; body: unknown }[];

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(['fix-rules'], []);
  client.setQueryData(['fix-proposals', 'pending'], [proposal]);
  client.setQueryData(['fix-proposals', 'history', 0], { items: [], has_more: false });
  client.setQueryData(['inventory-groups', false], [{ id: 3, name: 'Lab' }]);
  client.setQueryData(['alert-rules'], [{ id: 11, name: 'Traffic', enabled: true, metric: proposal.metric }]);
  client.setQueryData(['diagnosis-runbooks'], [{
    id: 12, version: 3, name: 'Export check', findings: { missing: 'No exports' }, device_types: ['cisco_ios'],
  }]);
  client.setQueryData(['saved-jobs'], [{
    id: 9, version: 2, name: 'Start export', playbook_name: 'Enable NetFlow Export', my_credential: { id: 5 },
    fix_operation: {
      alerts: [['threshold', proposal.metric]], verification, device_types: ['cisco_ios'], input_bindings: definition.input_bindings,
    },
  }]);
  state.features = ['jobs', 'jobs.write', 'monitoring', 'inventory'];
  state.role = 'user';
  state.confirm.mockReset().mockResolvedValue(true);
  state.alert.mockReset();
  writes = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    if (init.method === 'GET') return Response.json(path.includes('history') ? { items: [], has_more: false } : []);
    const body = JSON.parse(String(init.body));
    writes.push({ path, method: init.method, body });
    if (path.endsWith('/preview')) return Response.json({ example_host_id: 7, inputs: { device_id: 7 } });
    return Response.json({ job_id: body.decision === 'approve' ? 55 : null });
  }));
});

afterEach(async () => {
  await act(async () => root.unmount());
  client.clear();
  host.remove();
  vi.unstubAllGlobals();
});

const render = (node: ReactNode) => act(async () => root.render(
  <QueryClientProvider client={client}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>,
));
const button = (label: string) => [...document.querySelectorAll('button')].find(b => b.textContent?.trim() === label);
async function click(label: string) {
  await act(async () => button(label)!.click());
  // React Query batches mutation notifications on the next turn.
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
}
function field(label: string) {
  return [...document.querySelectorAll('label')].find(l => l.textContent?.trim() === label)!.control as HTMLInputElement | HTMLSelectElement;
}
async function enter(label: string, value: string) {
  const el = field(label);
  await act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')!.set!.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
  });
}

describe('Fixes', () => {
  it('builds a reviewed fix, discards the preview on change and saves only the newly previewed choices', async () => {
    await render(<FixesTab />);
    await click('New fix');
    await enter('Fix name', definition.name);
    await enter('Live saved job', '9:2');
    await enter('Inventory group', '3');
    await enter('Alert type and metric', 'threshold:if_in_rate_bps');
    await enter('Alert rule', '11');
    await enter('Reviewer access group IDs', '4, 8');
    await act(async () => field('Require an active change window').click());
    await act(async () => field('Cisco IOS').click());
    await click('Preview fix');
    expect(document.body.textContent).toContain('Example device #7');
    await enter('Minimum severity', 'critical');
    expect(button('Save disabled')).toBeUndefined();
    await click('Preview fix');
    await click('Save disabled');
    expect(writes.map(w => w.path)).toEqual(['/api/fix-rules/preview', '/api/fix-rules/preview', '/api/fix-rules']);
    expect(writes[1].body).toEqual(definition);
    expect(writes[2]).toEqual({ path: '/api/fix-rules', method: 'POST', body: definition });
  });

  it('edits the opened revision, replacing an alert with a versioned finding while preserving safeguards', async () => {
    client.setQueryData(['fix-rules'], [rule]);
    await render(<FixesTab />);
    await click('Edit');
    await enter('Propose when', 'diagnosis');
    await enter('Diagnosis runbook', '12:3');
    await enter('Finding', 'missing');
    await act(async () => field('Cisco IOS').click());
    await click('Preview fix');
    await act(async () => { client.setQueryData(['fix-rules'], [{ ...rule, revision: 7 }]); });
    await click('Save disabled');
    expect(writes[1]).toEqual({
      path: '/api/fix-rules/17', method: 'PUT',
      body: { ...definition, revision: 6, trigger: { kind: 'diagnosis', runbook_id: 12, runbook_version: 3, finding_code: 'missing' } },
    });
  });

  it.each([
    { role: 'user', owner: 'operator' },
    { role: 'admin', owner: 'another-requester' },
  ])('lets the $role stop a switched-on fix while its alert rule is disabled', async ({ role, owner }) => {
    state.role = role;
    const row = { ...blocked, owner_name: owner };
    client.setQueryData(['fix-rules'], [row]);
    await render(<FixesTab />);
    expect(host.textContent).toContain('Blocked');
    expect(host.textContent).toContain('Alert rule is disabled');
    expect(host.textContent).toContain('Proposals can resume');
    expect(button('Enable')).toBeUndefined();
    if (role === 'admin') expect(button('Edit')).toBeUndefined();
    await click('Disable');
    expect(writes).toEqual([{ path: '/api/fix-rules/17', method: 'PATCH', body: { revision: 6, enabled: false } }]);
    // Once the alert rule returns, the stored off switch still wins.
    await act(async () => {
      client.setQueryData(['fix-rules'], [{ ...row, revision: 7, stored_enabled: false, problem: null }]);
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    expect(host.textContent).toContain('Disabled');
    expect(button('Disable')).toBeUndefined();
    expect(!!button('Enable')).toBe(role === 'user');
  });

  it('keeps a blocked fix read-only for another requester and distinguishes a switch already off', async () => {
    client.setQueryData(['fix-rules'], [
      { ...blocked, owner_name: 'another-requester' },
      { ...blocked, id: 18, stored_enabled: false },
    ]);
    await render(<FixesTab />);
    expect(host.textContent).toContain('Blocked');
    expect(host.textContent).toContain('Disabled');
    expect(button('Disable')).toBeUndefined();
    expect(button('Enable')).toBeUndefined();
  });

  it('shows the approver and recovery outcome to a reader without authoring or decision controls', async () => {
    state.features = ['jobs', 'monitoring'];
    client.setQueryData(['fix-rules'], [rule]);
    client.setQueryData(['fix-proposals', 'history', 0], { items: [{
      ...proposal, job_id: 55, state: 'verified', decided_by: 'reviewer', rule_id: 17,
    }], has_more: false });
    await render(<><FixesTab /><ProposedFix fix={proposal} /></>);
    expect(host.textContent).toContain('Approved by reviewer');
    expect(host.textContent).toContain('Recovery verified');
    for (const label of ['New fix', 'Edit', 'Disable', 'Delete', 'Approve fix', 'Deny fix']) expect(button(label)).toBeUndefined();
  });

  it('approves the exact alert plan only after acknowledging its warning', async () => {
    state.features = ['jobs', 'jobs.approve', 'monitoring'];
    await render(<ProposedFix fix={proposal} />);
    for (const text of ['edge-lab', 'Start export', 'collector_ip', 'Dry run', 'ip flow-export destination']) {
      expect(host.textContent).toContain(text);
    }
    state.confirm.mockResolvedValueOnce(false);
    await click('Approve fix');
    expect(writes).toHaveLength(0);
    await click('Approve fix');
    expect(state.confirm).toHaveBeenCalledWith(expect.objectContaining({ confirmLabel: 'Acknowledge and approve' }));
    expect(writes).toEqual([{ path: '/api/fix-rules/proposals/31/decision', method: 'POST',
      body: { revision: 5, decision: 'approve', warning_ack: 'reviewed-window' } }]);
    expect(button('Approve fix')).toBeUndefined();
  });

  it('allows denial in the inbox even when a window blocks approval', async () => {
    state.features = ['jobs', 'jobs.approve', 'monitoring'];
    client.setQueryData(['fix-proposals', 'pending'], [{ ...proposal, gate: { block: 'Window closed' } }]);
    await render(<FixReviewList />);
    expect(button('Approve fix')?.disabled).toBe(true);
    await click('Deny fix');
    expect(writes).toEqual([{ path: '/api/fix-rules/proposals/31/decision', method: 'POST',
      body: { revision: 5, decision: 'deny' } }]);
    expect(button('Deny fix')).toBeUndefined();
  });

  it('refreshes the queue after another reviewer decides first, without retrying the change', async () => {
    state.features = ['jobs', 'jobs.approve', 'monitoring'];
    await render(<FixReviewList />);
    vi.mocked(fetch).mockResolvedValueOnce(Response.json({ detail: 'Already decided' }, { status: 409 }));
    await click('Deny fix');
    expect(state.alert).toHaveBeenCalledWith(expect.objectContaining({ variant: 'error' }));
    expect(vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
    expect(button('Deny fix')).toBeUndefined();
  });
});
