// @vitest-environment jsdom
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { AlertStopEntity, AlertStopTargets } from '@/api/monitoring';

import { AlertGroupActions } from './AlertGroupActions';
import { entitiesRulePrefill } from './stopTargets';

const state = vi.hoisted(() => ({
  auth: { role: 'admin' } as Record<string, unknown>,
  targets: { host_ids: [], entities: [] } as AlertStopTargets,
  fetched: [] as unknown[],
  acked: [] as unknown[],
  resolved: [] as unknown[],
  modes: [] as unknown[],
  alerts: [] as { title?: string; message: string }[],
  confirms: [] as { title?: string }[],
  confirm: true,
}));

vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: state.auth }),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({
    alert: (a: { message: string }) => {
      state.alerts.push(a);
      return Promise.resolve();
    },
    confirm: (c: { title?: string }) => {
      state.confirms.push(c);
      return Promise.resolve(state.confirm);
    },
  }),
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  fetchAlertStopTargets: (filter: unknown) => {
    state.fetched.push(filter);
    return Promise.resolve(state.targets);
  },
  useUndoAlertBulkChange: () => ({ mutateAsync: vi.fn() }),
  useAcknowledgeMatchingAlerts: () => ({
    isPending: false,
    mutateAsync: (body: unknown) => {
      state.acked.push(body);
      return Promise.resolve({ acknowledged: 3 });
    },
  }),
  usePreviewResolveMatchingAlerts: () => ({
    isPending: false,
    mutateAsync: () => Promise.resolve({ matching: 3, max_id: 99 }),
  }),
  useResolveMatchingAlerts: () => ({
    isPending: false,
    mutateAsync: (body: unknown) => {
      state.resolved.push(body);
      return Promise.resolve({ resolved: 3 });
    },
  }),
}));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  previewHostsMonitoringMode: (ids: number[]) => Promise.resolve({ host_ids: ids, skipped: 0 }),
  useSetDevicesMonitoringMode: () => ({
    mutateAsync: (body: unknown) => {
      state.modes.push(body);
      return Promise.resolve({ updated: 2, skipped: 0, alerts_closed: 3 });
    },
  }),
  useUndoMonitoringModeChange: () => ({ mutateAsync: vi.fn() }),
  useSetHostsMonitoringMode: () => ({ isPending: false, error: null, mutate: vi.fn() }),
}));
// The two existing dialogs, shown by what they were opened with.
vi.mock('@/pages/Inventory/BulkMonitoringModeModal', () => ({
  BulkMonitoringModeModal: ({ hostIds, onChoose }: { hostIds: number[]; onChoose: (m: string) => void }) => (
    <button type="button" data-hosts={hostIds.join(',')} onClick={() => onChoose('off')}>
      Choose mode
    </button>
  ),
}));
vi.mock('./TopologyRuleModal', () => ({
  TopologyRuleModal: ({ initial, note }: { initial: unknown; note: string }) => (
    <div data-rule={JSON.stringify(initial)}>{note}</div>
  ),
}));

const AP: AlertStopEntity = {
  provider: 'meraki',
  org_ref: 1,
  entity_type: 'device',
  name: 'ap-lobby',
  site: 'Depot North',
  raw_status: 'dormant',
};
const AP_2: AlertStopEntity = { ...AP, name: 'ap-dock', site: 'Depot South' };

let host: HTMLDivElement;
let root: Root;

async function render(ackFilter: 'open' | 'resolved' = 'open') {
  await act(async () =>
    root.render(
      <MemoryRouter>
        <AlertGroupActions
          name="Depot North"
          total={3}
          ackFilter={ackFilter}
          filter={{ state: 'open', severity: '', q: '', metric: '', source: '', group_by: 'site', group_key: '7' }}
        />
      </MemoryRouter>,
    ),
  );
}

async function click(text: string) {
  const button = [...document.querySelectorAll('button')].find((b) => b.textContent === text);
  expect(button, text).toBeTruthy();
  await act(async () => button!.click());
}

const hosts = () => document.querySelector('[data-hosts]')?.getAttribute('data-hosts');
const rule = () => {
  const found = document.querySelector('[data-rule]');
  return found ? (JSON.parse(found.getAttribute('data-rule')!) as Record<string, string>) : null;
};

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  Object.assign(state, { auth: { role: 'admin' }, confirm: true });
  state.targets = { host_ids: [], entities: [] };
  for (const list of [state.fetched, state.acked, state.resolved, state.modes, state.alerts, state.confirms]) {
    list.length = 0;
  }
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  document.body.innerHTML = '';
});

describe('a group of alerts', () => {
  it('acknowledges and resolves exactly its own alerts, after a confirmation', async () => {
    await render();
    await click('Acknowledge all');
    expect(state.acked[0]).toMatchObject({ group_by: 'site', group_key: '7' });
    await click('Resolve all');
    expect(state.resolved[0]).toMatchObject({ group_by: 'site', group_key: '7', state: 'open', max_id: 99 });
    expect(state.confirms.map((c) => c.title)).toEqual(['Acknowledge all: Depot North', 'Resolve all: Depot North']);
  });

  it('changes nothing when the confirmation is cancelled', async () => {
    state.confirm = false;
    await render();
    await click('Acknowledge all');
    await click('Resolve all');
    expect([...state.acked, ...state.resolved]).toEqual([]);
  });

  it('of inventory devices opens the monitoring mode dialog and sets the chosen mode', async () => {
    state.targets = { host_ids: [4, 9], entities: [] };
    await render();
    await click('Stop monitoring');
    expect(state.fetched[0]).toMatchObject({ group_by: 'site', group_key: '7' });
    expect(hosts()).toBe('4,9');
    expect(rule()).toBeNull();
    await click('Choose mode');
    expect(state.modes).toEqual([{ hostIds: [4, 9], mode: 'off' }]);
    expect(hosts()).toBeUndefined();
  });

  it('of collected items opens the not monitored rule form filled in', async () => {
    state.targets = { host_ids: [], entities: [AP] };
    await render();
    await click('Stop monitoring');
    expect(hosts()).toBeUndefined();
    expect(rule()).toMatchObject({ provider: 'meraki', org_ref: '1', entity_type: 'device', name_contains: 'ap-lobby' });
  });

  it('of both asks which, then opens that dialog', async () => {
    state.targets = { host_ids: [4], entities: [AP, AP_2] };
    await render();
    await click('Stop monitoring');
    expect(hosts()).toBeUndefined();
    expect(rule()).toBeNull();
    expect(document.body.textContent).toContain('1 inventory device');
    await click('2 collected items');
    expect(rule()).toMatchObject({ provider: 'meraki', raw_status: 'dormant', site: '', name_contains: '' });
  });

  it('of nothing that can be stopped says so', async () => {
    await render();
    await click('Stop monitoring');
    expect(state.alerts[0].title).toBe('Nothing to stop monitoring');
  });

  it('offers a read-only user nothing', async () => {
    state.auth = { role: 'viewer', feature_access: ['monitoring', 'inventory'], write_access: [] };
    await render();
    expect(host.querySelectorAll('button')).toHaveLength(0);
  });

  it('offers a user limited to some devices no rule', async () => {
    state.auth = { role: 'admin', object_scope: { restricted: true } };
    state.targets = { host_ids: [], entities: [AP] };
    await render();
    await click('Stop monitoring');
    expect(rule()).toBeNull();
    expect(state.alerts[0].title).toBe('Nothing to stop monitoring');
  });

  it('offers no acknowledge or resolve on resolved alerts', async () => {
    await render('resolved');
    expect([...host.querySelectorAll('button')].map((b) => b.textContent)).toEqual(['Stop monitoring']);
  });
});

describe('entitiesRulePrefill', () => {
  it('leaves the form empty when the items share nothing', () => {
    const other = { provider: 'cato', org_ref: 2, entity_type: 'site', name: 'x', site: '', raw_status: 'down' };
    const { values, note } = entitiesRulePrefill([AP, other]);
    expect(Object.values(values).every((v) => v === '')).toBe(true);
    expect(note).toContain('nothing in common');
  });
});
