// @vitest-environment jsdom
// Not monitored rules: the form and its live match count, the Configure tab
// that lists them, the form filled in from the Integrations filters and the
// state filter that lists what is excluded.
import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { ListedTopologyRule, TopologyRuleConditions } from '@/api/monitoring';
import { matchesAvailabilityState } from '@/pages/Dashboard/sourceHealth';

import { NotMonitoredTab } from './NotMonitoredTab';
import { TopologyAvailabilityPanel } from './TopologyAvailabilityPanel';
import { tunnelEntity } from './topologyEntitiesTesting';
import { TopologyRuleModal } from './TopologyRuleModal';
import { EMPTY_RULE_FORM, ruleConditions, rulePrefill } from './topologyRules';

const state = vi.hoisted(() => ({
  auth: { role: 'admin' } as Record<string, unknown>,
  rules: [] as unknown[],
  previewed: [] as unknown[],
  previewError: null as Error | null,
  save: vi.fn(),
  setEnabled: vi.fn(),
  remove: vi.fn(),
  confirm: vi.fn(),
  alert: vi.fn(),
}));

const RULE: ListedTopologyRule = {
  id: 3,
  provider: 'meraki',
  org_ref: 7,
  entity_type: 'tunnel',
  raw_status: 'down',
  site: '',
  name_contains: 'Partner',
  down_days: 14,
  enabled: true,
  reason: 'Peer retired',
  created_by: 'alice',
  created_at: '2026-12-01 10:00:00',
  updated_at: '2026-12-01 10:00:00',
  match_count: 7,
  match_names: ['Branch-1 - Partner VPN', 'Branch-2 - Partner VPN'],
};

vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ alert: state.alert, confirm: state.confirm }),
}));
vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: state.auth }),
}));
vi.mock('@/api/compliance', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/compliance')>()),
  useInventoryGroups: () => ({ data: undefined }),
}));
vi.mock('@/api/monitoring', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/api/monitoring')>();
  const { tunnelEntity } = await import('./topologyEntitiesTesting');
  const loaded = (data: unknown) => ({ data, error: null, isPending: false });
  const idle = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false };
  const summary = {
    entity_count: 3,
    up: 0,
    degraded: 0,
    down: 2,
    unknown: 0,
    muted: 0,
    not_monitored: 1,
    avg_uptime_pct: 0,
    total_outages: 2,
    orgs: [{ provider: 'meraki', org_ref: 7, org_name: 'Example Org', entity_count: 3 }],
    entities: [
      tunnelEntity(1),
      tunnelEntity(2),
      tunnelEntity(9, {
        not_monitored: {
          id: 3, provider: '', org_ref: null, entity_type: '', raw_status: '', site: 'Branch-9', name_contains: '',
          down_days: null, enabled: true, reason: 'Closed branch', created_by: 'alice',
          created_at: '2026-12-01 10:00:00', updated_at: '2026-12-01 10:00:00',
        },
      }),
    ],
  };
  return {
    ...real,
    useTopologyAvailabilitySummary: () => loaded(summary),
    useTopologyAvailabilityOutages: () => loaded({ outages: [] }),
    useUnmuteTopologyEntity: () => idle,
    useBulkUnmuteTopologyEntities: () => idle,
    useTopologyRules: () => loaded({ rules: state.rules }),
    // The count answers for the conditions asked: 4 with a name, else 12.
    useTopologyRulePreview: (c: TopologyRuleConditions | null) => {
      if (c) state.previewed.push(c);
      const count = c?.name_contains ? 4 : 12;
      const data = c && !state.previewError ? { count, entities: [{ name: 'Branch-1 - Partner VPN' }] } : undefined;
      return { data, error: c ? state.previewError : null, isFetching: false };
    },
    useSaveTopologyRule: () => ({ mutateAsync: state.save, isPending: false }),
    useSetTopologyRuleEnabled: () => ({ mutateAsync: state.setEnabled, isPending: false }),
    useDeleteTopologyRule: () => ({ mutateAsync: state.remove, isPending: false }),
  };
});

let root: Root;
let host: HTMLElement;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers();
  state.auth = { role: 'admin' };
  state.rules = [RULE];
  state.previewed = [];
  state.previewError = null;
  state.save.mockReset().mockResolvedValue({});
  state.setEnabled.mockReset().mockResolvedValue({});
  state.remove.mockReset().mockResolvedValue({});
  state.confirm.mockReset().mockResolvedValue(true);
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.useRealTimers();
});

async function show(node: ReactNode, url = '/') {
  await act(async () => root.render(<MemoryRouter initialEntries={[url]}>{node}</MemoryRouter>));
}

const button = (label: string) =>
  [...host.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === label);
const field = <T extends HTMLInputElement | HTMLSelectElement>(suffix: string) =>
  host.querySelector<T>(`[role="dialog"] [id$="-${suffix}"]`)!;

async function click(label: string) {
  await act(async () => button(label)!.click());
}

async function type(suffix: string, value: string) {
  const input = field(suffix);
  const proto = input instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(input, value);
    input.dispatchEvent(new Event(input instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
  });
}

const settle = () => act(async () => vi.advanceTimersByTime(300));

describe('the rule form', () => {
  it('cannot save without a condition and asks for no count', async () => {
    await show(<TopologyRuleModal initial={EMPTY_RULE_FORM} onClose={vi.fn()} />);
    expect(host.textContent).toContain('Set at least one condition');
    expect(button('Add rule')!.disabled).toBe(true);
    expect(state.previewed).toEqual([]);
  });

  it('shows the count of the conditions in the form, and saves only once it is theirs', async () => {
    const onClose = vi.fn();
    await show(<TopologyRuleModal initial={EMPTY_RULE_FORM} onClose={onClose} />);
    await type('site', 'Branch-1');
    // Typed but not counted yet: no stale number, no save.
    expect(host.textContent).toContain('Counting');
    expect(button('Add rule')!.disabled).toBe(true);
    await settle();
    expect(host.textContent).toContain('Matches 12 now.');
    await type('name_contains', ' Partner ');
    expect(host.textContent).not.toContain('Matches 12');
    expect(button('Add rule')!.disabled).toBe(true);
    await settle();
    expect(host.textContent).toContain('Matches 4 now.');
    expect(host.textContent).toContain('and 3 more');
    await type('reason', ' retired ');
    await click('Add rule');
    expect(state.save).toHaveBeenCalledWith({
      id: null,
      body: {
        provider: '', org_ref: null, entity_type: '', raw_status: '', site: 'Branch-1', name_contains: 'Partner',
        down_days: null, reason: 'retired',
      },
    });
    expect(onClose).toHaveBeenCalled();
  });

  it('refuses days that are not a whole number of 1 or more', async () => {
    await show(<TopologyRuleModal initial={{ ...EMPTY_RULE_FORM, site: 'Hub' }} onClose={vi.fn()} />);
    for (const bad of ['0', '1.5', 'x']) {
      await type('days', bad);
      await settle();
      expect(host.textContent).toContain('Enter a whole number of days');
      expect(button('Add rule')!.disabled).toBe(true);
    }
  });

  it('keeps the dialog and what was typed when the count or the save fails', async () => {
    const onClose = vi.fn();
    state.previewError = new Error('no connection');
    await show(<TopologyRuleModal initial={{ ...EMPTY_RULE_FORM, site: 'Hub' }} onClose={onClose} />);
    expect(host.textContent).toContain('Could not count what this matches: no connection');
    expect(button('Add rule')!.disabled).toBe(true);
    state.previewError = null;
    state.save.mockRejectedValue(new Error('Rule not found'));
    await type('site', 'Hub-2');
    await settle();
    await click('Add rule');
    expect(host.textContent).toContain('Rule not found');
    expect(field('site').value).toBe('Hub-2');
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('Configure > Not monitored', () => {
  it('lists what each rule matches, who made it and why', async () => {
    state.rules = [RULE, { ...RULE, id: 4, enabled: false }];
    await show(<NotMonitoredTab />);
    const text = host.textContent!;
    for (const part of [
      'Organization: Example Org', 'Type: Tunnel', 'Name contains: Partner', 'Down for more than 14 day(s)',
      'Peer retired', 'alice', 'Would match 7', 'Branch-2 - Partner VPN and 5 more',
    ]) {
      expect(text).toContain(part);
    }
  });

  it('edits a rule keeping every condition, including one no longer tracked', async () => {
    state.rules = [{ ...RULE, org_ref: 99 }];
    await show(<NotMonitoredTab />);
    await click('Edit');
    expect(field('org').value).toBe('99');
    await type('reason', 'Still retired');
    await click('Save rule');
    expect(state.save).toHaveBeenCalledWith({
      id: 3,
      body: {
        provider: 'meraki', org_ref: 99, entity_type: 'tunnel', raw_status: 'down', site: '', name_contains: 'Partner',
        down_days: 14, reason: 'Still retired',
      },
    });
  });

  it('shows the type of a rule that is not among the offered ones', async () => {
    state.rules = [{ ...RULE, entity_type: 'gateway' }];
    await show(<NotMonitoredTab />);
    await click('Edit');
    const select = field<HTMLSelectElement>('type');
    expect(select.value).toBe('gateway');
    expect(select.selectedOptions[0].textContent).toBe('gateway');
  });

  it('turns a rule off, and deletes one only after a confirm', async () => {
    await show(<NotMonitoredTab />);
    await click('Turn off');
    expect(state.setEnabled).toHaveBeenCalledWith({ id: 3, enabled: false });
    state.confirm.mockResolvedValueOnce(false);
    await click('Delete');
    expect(state.remove).not.toHaveBeenCalled();
    await click('Delete');
    expect(state.remove).toHaveBeenCalledWith(3);
  });

  it.each([
    ['without monitoring write', { role: 'user', feature_access: ['monitoring'] }],
    ['limited to inventory groups', { role: 'admin', object_scope: { restricted: true } }],
  ])('offers no changes to an account %s', async (_, auth) => {
    state.auth = auth;
    await show(<NotMonitoredTab />);
    expect(host.textContent).toContain('Peer retired');
    expect(host.querySelectorAll('button')).toHaveLength(0);
  });
});

describe('Availability & SLA > Integrations', () => {
  it("opens the form filled in from the filters with 'Stop monitoring these'", async () => {
    await show(<TopologyAvailabilityPanel />, '/x?source=meraki:7&type=tunnel&state=down');
    await click('Stop monitoring these');
    expect(field('provider').value).toBe('meraki');
    expect(field('org').value).toBe('7');
    expect(field('type').value).toBe('tunnel');
    // Every listed row reports the same status.
    expect(field('raw_status').value).toBe('down');
    expect(host.textContent).toContain('which list 2.');
    expect(host.textContent).toContain('Matches 12 now.');
  });

  it("opens the form for one group of what is down, with its match count", async () => {
    await show(<TopologyAvailabilityPanel />);
    await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="Stop monitoring: Branch-1"]')!.click());
    expect(field('site').value).toBe('Branch-1');
    await settle();
    expect(host.textContent).toContain('Matches 12 now.');
  });

  it('offers it only to an account that may write rules', async () => {
    state.auth = { role: 'user', feature_access: ['monitoring'] };
    await show(<TopologyAvailabilityPanel />);
    expect(button('Stop monitoring these')).toBeUndefined();
  });

  it('lists what is excluded under the Not monitored state, and only there as down', async () => {
    await show(<TopologyAvailabilityPanel />, '/x?state=not_monitored');
    expect(host.textContent).toContain('Branch-9 - Partner VPN');
    expect(host.textContent).not.toContain('Branch-1 - Partner VPN');
    const excluded = tunnelEntity(9, { not_monitored: {} as never });
    expect(matchesAvailabilityState(excluded, 'down')).toBe(false);
    expect(matchesAvailabilityState(excluded, 'problem')).toBe(false);
    expect(matchesAvailabilityState(excluded, 'not_monitored')).toBe(true);
  });
});

describe('filling a rule in from the filters', () => {
  const rows = [tunnelEntity(1), tunnelEntity(2, { raw_status: 'dormant', current_state: 'degraded' })];
  const none = { provider: '', orgRef: null, entityType: '', stateFilter: null, search: '' };

  it('leaves the form empty without filters', () => {
    const { values, note } = rulePrefill(none, rows, rows);
    expect(values).toEqual(EMPTY_RULE_FORM);
    expect(note).toBe('');
    expect(ruleConditions(values)).toBeNull();
  });

  it('turns a search for a site into the site, other text into name contains', () => {
    const at = [tunnelEntity(1, { name: 'uplink-a', site: 'Hub' })];
    expect(rulePrefill({ ...none, search: 'hub' }, at, at).values).toMatchObject({ site: 'Hub', name_contains: '' });
    expect(rulePrefill({ ...none, search: 'Partner' }, rows, rows).values.name_contains).toBe('Partner');
  });

  it('says so when a state filter cannot be carried over', () => {
    const { values, note } = rulePrefill({ ...none, stateFilter: 'problem' }, rows, rows);
    expect(values.raw_status).toBe('');
    expect(note).toContain('State filter is not carried over');
  });
});
