import { isValidElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { AlertRule } from '@/api/monitoring';

import { RuleFormModal, RulesTab } from './RulesTab';

const state = vi.hoisted(() => ({
  rules: [] as unknown[],
  modalChildren: null as unknown,
  create: vi.fn(),
  update: vi.fn(),
}));

const query = (data: unknown) => ({
  isError: false,
  isPending: false,
  isFetching: false,
  data,
  error: null,
  refetch: () => {},
});

// Rendered in place (no document.body in the node environment); the children
// are kept so the test can submit the form.
vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children }: { isOpen: boolean; title?: string; children: ReactNode }) => {
    state.modalChildren = children;
    return isOpen ? <div role="dialog"><h3>{title}</h3>{children}</div> : null;
  },
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { role: 'admin' } }) }));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => query([]),
  useHostOptions: () => query([]),
}));
vi.mock('@/api/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/settings')>()),
  useNotificationChannels: () => query({ channels: [] }),
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useOpenAlertCountsByRule: () => query({ by_rule: { '4': 2 }, by_metric: {} }),
  useAlertRules: () => query(state.rules),
  useCreateAlertRule: () => ({ isPending: false, mutate: state.create }),
  useUpdateAlertRule: () => ({ isPending: false, mutate: state.update, mutateAsync: async () => ({}) }),
  useDeleteAlertRule: () => ({ isPending: false, mutateAsync: async () => ({}) }),
  useOidProfiles: () => query([]),
}));

// Invented rule in the shape of GET /api/monitoring/rules.
function rule(over: Partial<AlertRule>): AlertRule {
  return {
    id: 4,
    name: 'Uplink errors',
    metric: 'if_in_errors_rate',
    operator: '>',
    value: 5,
    severity: 'warning',
    enabled: true,
    cooldown_minutes: 15,
    escalate_after_minutes: 0,
    interface_scope: 'critical',
    interface_match: 'Te*',
    ...over,
  };
}

/** Submits the form the modal holds, as a click on Save/Create would. */
function submit() {
  const form = state.modalChildren;
  if (!isValidElement(form)) throw new Error('no form rendered');
  (form.props as { onSubmit: (e: { preventDefault: () => void }) => void }).onSubmit({ preventDefault: () => {} });
}

const renderForm = (r: AlertRule | null) => renderToStaticMarkup(<RuleFormModal rule={r} onClose={() => {}} />);

describe('RulesTab interface rules', () => {
  beforeEach(() => {
    state.rules = [];
    state.modalChildren = null;
    state.create.mockReset();
    state.update.mockReset();
  });

  it('offers the per-interface metrics in their own group', () => {
    const html = renderForm(null);
    expect(html).toContain('<optgroup label="Device metrics">');
    expect(html).toContain('<optgroup label="Per-interface metrics (one alert per interface)">');
    expect(html).toContain('<option value="if_utilization_pct">Interface utilization (% of speed)</option>');
    expect(html.indexOf('value="if_down"')).toBeGreaterThan(html.indexOf('Per-interface metrics'));
  });

  it('shows the interface fields only for an interface metric', () => {
    let html = renderForm(null);
    expect(html).not.toContain('Name matches');
    expect(html).not.toContain('Critical interfaces only');

    html = renderForm(rule({}));
    expect(html).toContain('>Interfaces</label>');
    expect(html).toContain('<option value="critical" selected="">Critical interfaces only</option>');
    expect(html).toContain('Name matches (optional)');
    expect(html).toContain('value="Te*"');
    expect(html).toContain('maxLength="128"');
    expect(html).toContain('at most 25 per device and rule');
  });

  it('sends empty interface fields when a device rule is created', () => {
    renderForm(null);
    submit();
    expect(state.create).toHaveBeenCalledTimes(1);
    expect(state.create.mock.calls[0][0]).toMatchObject({ metric: 'cpu', interface_scope: '', interface_match: '' });
  });

  it('sends the interface selection when an interface rule is edited', () => {
    renderForm(rule({}));
    submit();
    expect(state.update).toHaveBeenCalledTimes(1);
    expect(state.update.mock.calls[0][0]).toMatchObject({
      id: 4,
      data: { metric: 'if_in_errors_rate', interface_scope: 'critical', interface_match: 'Te*' },
    });
  });

  it('clears the interface fields on an edit to a device metric', () => {
    // A rule switched to CPU still carries its old interface fields; the save clears them.
    renderForm(rule({ metric: 'cpu' }));
    submit();
    expect(state.update.mock.calls[0][0]).toMatchObject({
      data: { metric: 'cpu', interface_scope: '', interface_match: '' },
    });
  });

  it('keeps an unknown metric selectable', () => {
    const html = renderForm(rule({ metric: 'custom_gone', interface_scope: '', interface_match: '' }));
    expect(html).toContain('<option value="custom_gone" selected="">custom_gone</option>');
    expect(html).not.toContain('Name matches');
  });

  it('shows the interface selection on the rule card', () => {
    state.rules = [rule({}), rule({ id: 5, name: 'CPU', metric: 'cpu', interface_scope: '', interface_match: '' })];
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <RulesTab />
      </MemoryRouter>,
    );
    expect(html).toContain(' · Interfaces: critical, Te*');
    expect(html.match(/Interfaces: /g)).toHaveLength(1);
    expect(html).not.toContain('role="dialog"');
  });

  it("links each rule's open alerts to the filtered Alerts list, and a one-device scope to the device", () => {
    state.rules = [
      rule({ host_id: 12, hostname: 'core-sw-01.example.com' }),
      rule({ id: 5, name: 'CPU', metric: 'cpu', interface_scope: '', interface_match: '' }),
    ];
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <RulesTab />
      </MemoryRouter>,
    );
    // Rule 4 has two open alerts (the mocked counts), rule 5 none.
    expect(html).toContain('href="/monitoring/alerts?rule=4"');
    expect(html).toContain('>2 open</a>');
    expect(html).not.toContain('/monitoring/alerts?rule=5');
    expect(html).toMatch(/Device: <a href="\/devices\/12"[^>]*>core-sw-01\.example\.com<\/a>/);
  });

  it('opens the editor of the rule an alert page links to (?rule=<id>)', () => {
    state.rules = [rule({}), rule({ id: 5, name: 'CPU', metric: 'cpu', interface_scope: '', interface_match: '' })];
    const html = renderToStaticMarkup(
      <MemoryRouter initialEntries={['/monitoring/configure?rule=5']}>
        <RulesTab />
      </MemoryRouter>,
    );
    expect(html).toContain('role="dialog"');
    expect(html).toMatch(/<input[^>]*value="CPU"/);
    // An id no rule has opens nothing.
    const none = renderToStaticMarkup(
      <MemoryRouter initialEntries={['/monitoring/configure?rule=99']}>
        <RulesTab />
      </MemoryRouter>,
    );
    expect(none).not.toContain('role="dialog"');
  });
});
