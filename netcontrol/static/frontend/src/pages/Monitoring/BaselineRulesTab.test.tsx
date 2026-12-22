// Configure > Rules, Kind Baseline rules: the table of baseline deviation
// rules and the write controls a user may use. Rendered without a DOM; the
// API hooks are mocked with invented data.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { BaselineRule } from '@/api/baselines';

import { BaselineRulesTab } from './BaselineRulesTab';

const { query, mutation, state } = vi.hoisted(() => ({
  query: (data: unknown) => ({ isError: false, isPending: false, data, error: null, refetch: () => {} }),
  mutation: () => ({ mutate: () => {}, mutateAsync: async () => ({}), isPending: false }),
  state: { rules: [] as unknown[] },
}));
const auth = vi.hoisted(() => ({ current: { role: 'admin' } as Record<string, unknown> }));

vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children }: { isOpen: boolean; title?: string; children: ReactNode }) =>
    isOpen ? <div role="dialog"><h3>{title}</h3>{children}</div> : null,
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: auth.current }) }));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => query([{ id: 4, name: 'Edge routers' }]),
  useHostOptions: () => query([]),
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useOpenAlertCountsByRule: () => query({ by_rule: {}, by_metric: { baseline_cpu_percent: 2 } }),
}));
vi.mock('./useCustomMetricOptions', () => ({ useCustomMetricOptions: () => [] }));
vi.mock('@/api/baselines', () => ({
  useBaselineRules: () => query(state.rules),
  useCreateBaselineRule: mutation,
  useUpdateBaselineRule: mutation,
  useDeleteBaselineRule: mutation,
}));

const RULE: BaselineRule = {
  id: 3,
  name: 'Edge CPU',
  description: '',
  metric_name: 'cpu_percent',
  host_id: null,
  group_id: 4,
  sensitivity: 2.5,
  min_samples: 50,
  learning_days: 21,
  enabled: true,
  severity: 'critical',
  cooldown_minutes: 15,
};

function render() {
  return renderToStaticMarkup(
    <MemoryRouter>
      <BaselineRulesTab />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  state.rules = [RULE, { ...RULE, id: 4, name: 'Latency', metric_name: 'response_time_ms', group_id: null, enabled: false }];
  auth.current = { role: 'admin' };
});

describe('BaselineRulesTab', () => {
  it('lists each rule: metric, normal range, learning, open alerts, severity and scope', () => {
    const html = render();
    expect(html).toContain('aria-label="Baseline rules"');
    expect(html).toContain('Edge CPU');
    expect(html).toContain('CPU %');
    expect(html).toContain('±2.5 standard deviations');
    expect(html).toContain('21 days');
    expect(html).toContain('at least 50 samples an hour');
    // Open alerts by the metric it raises, linked to the Alerts list.
    expect(html).toContain('2 open');
    expect(html).toContain('baseline_cpu_percent');
    expect(html).toContain('Edge routers');
    expect(html).toContain('(disabled)');
    expect(html).toContain('+ New Baseline Rule');
    expect(html).toContain('>Disable<');
    expect(html).toContain('>Enable<');
  });

  it('shows no write controls to a user who may not change monitoring', () => {
    auth.current = { role: 'viewer', feature_access: ['monitoring'] };
    const html = render();
    expect(html).toContain('Edge CPU');
    expect(html).not.toContain('New Baseline Rule');
    expect(html).not.toContain('>Edit<');
  });

  it('says how to start when there is no rule', () => {
    state.rules = [];
    expect(render()).toContain('No baseline rules');
  });
});
