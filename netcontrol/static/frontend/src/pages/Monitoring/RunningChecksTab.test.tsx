// Configure > Rules, Kind Running state checks: the table of checks and the
// write controls a user may use. Rendered without a DOM; the API hooks are
// mocked with invented data.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { RunningCheck } from '@/api/runningChecks';

import { RunningChecksTab } from './RunningChecksTab';

const { query, mutation, state } = vi.hoisted(() => ({
  query: (data: unknown) => ({ isError: false, isPending: false, data, error: null, refetch: () => {} }),
  mutation: () => ({ mutate: () => {}, mutateAsync: async () => ({}), isPending: false }),
  state: { checks: [] as unknown[], auth: {} as Record<string, unknown> },
}));

vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => query([{ id: 7, name: 'Edge routers' }]),
  useHostOptions: () => query([]),
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useOpenAlertCountsByRule: () => query({ by_rule: {}, by_metric: { running_check_4: 2 } }),
}));
vi.mock('@/api/runningChecks', () => ({
  useRunningChecks: () => query(state.checks),
  useRunningCheckResults: () => query({ results: [] }),
  useCreateRunningCheck: mutation,
  useUpdateRunningCheck: mutation,
  useDeleteRunningCheck: mutation,
  useRunRunningCheck: mutation,
}));

const CHECK: RunningCheck = {
  id: 4,
  name: 'Peers up',
  description: 'Both upstreams',
  enabled: true,
  host_id: null,
  group_id: 7,
  read: 'neighbors',
  params: { protocol: 'bgp' },
  operator: '>=',
  expected: 2,
  severity: 'critical',
  interval_seconds: 900,
  on_alerts: ['host_unreachable'],
  alert_metric: 'running_check_4',
  running: false,
  passing: 5,
  failing: 2,
  unread: 0,
  last_run_at: '2026-12-14T10:00:00Z',
  last_checked_at: '2026-12-14T10:00:05Z',
};
const POLLED: RunningCheck = {
  ...CHECK, id: 5, name: 'CPU calm', read: 'metric', params: { metric: 'cpu_percent' }, enabled: false, passing: 0, failing: 0, last_checked_at: null,
};

const render = () => renderToStaticMarkup(<MemoryRouter><RunningChecksTab /></MemoryRouter>);
const count = (html: string, text: string) => html.split(text).length - 1;

beforeEach(() => {
  state.checks = [CHECK, POLLED];
  state.auth = { role: 'admin' };
});

describe('RunningChecksTab', () => {
  it('lists what each check reads and expects, when it runs, its devices and open alerts', () => {
    const html = render();
    for (const text of [
      'aria-label="Running state checks"', 'Peers up', 'Both upstreams', 'Edge routers', 'BGP neighbors up', 'At least 2',
      'Every 15 min', 'On alert: host_unreachable', '2 fail', '5 pass', '2 open', 'No result yet', '(disabled)', '+ New Check',
    ]) expect(html).toContain(text);
    expect(html).not.toContain('0 not read');
    expect(count(html, 'Run now')).toBe(2);
  });

  it('says a check is running', () => {
    state.checks = [{ ...CHECK, running: true }];
    expect(render()).toContain('Running…');
  });

  it('shows a viewer the results and no write control', () => {
    state.auth = { role: 'user', feature_access: ['monitoring', 'jobs', 'jobs.write'] };
    const html = render();
    expect(html).toContain('aria-label="Results of Peers up"');
    for (const text of ['Run now', '>Edit<', '+ New Check', 'Delete']) expect(html).not.toContain(text);
  });

  it('keeps the checks that sign in to devices for a user who may modify Jobs', () => {
    state.auth = { role: 'user', feature_access: ['monitoring', 'monitoring.write', 'jobs'] };
    const html = render();
    expect(count(html, 'Run now')).toBe(1);
    expect(html).toContain('aria-label="Edit CPU calm"');
    expect(html).not.toContain('aria-label="Edit Peers up"');
  });

  it('says so when there is none', () => {
    state.checks = [];
    expect(render()).toContain('No running state checks');
  });
});
