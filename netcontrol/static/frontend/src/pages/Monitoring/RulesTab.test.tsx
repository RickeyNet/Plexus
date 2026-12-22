import { isValidElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { AlertRule, AlertRuleTestResult } from '@/api/monitoring';

import { RuleFormModal, RulesTab } from './RulesTab';

const state = vi.hoisted(() => ({
  rules: [] as unknown[],
  modalChildren: null as unknown,
  create: vi.fn(),
  update: vi.fn(),
  test: vi.fn(),
  testResult: undefined as unknown,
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
const auth = vi.hoisted(() => ({ current: { role: 'admin' } as Record<string, unknown> }));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: auth.current }) }));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => query([]),
  useHostOptions: () => query([]),
}));
vi.mock('@/api/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/settings')>()),
  useNotificationChannels: () => query({ channels: [] }),
}));
// Invented escalation policies (GET /api/escalation-policies).
vi.mock('@/api/escalation', () => ({
  useEscalationPolicies: () =>
    query({
      policies: [
        { id: 1, name: 'Network', is_default: true, enabled: true, steps: [] },
        { id: 2, name: 'Core paging', is_default: false, enabled: true, steps: [] },
      ],
      rotations: [],
    }),
}));
vi.mock('@/api/floorPlan', () => ({ useGeoSites: () => query([{ id: 7, name: 'Site Alpha' }]) }));
vi.mock('@/api/customData', () => ({ useTags: () => query([{ id: 3, name: 'core' }]) }));
vi.mock('@/api/restPollers', () => ({ useRestPollers: () => query({ pollers: [] }) }));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useOpenAlertCountsByRule: () => query({ by_rule: { '4': 2 }, by_metric: {} }),
  useAlertRules: () => query(state.rules),
  useCreateAlertRule: () => ({ isPending: false, mutate: state.create }),
  useUpdateAlertRule: () => ({ isPending: false, mutate: state.update, mutateAsync: async () => ({}) }),
  useDeleteAlertRule: () => ({ isPending: false, mutateAsync: async () => ({}) }),
  useOidProfiles: () => query([]),
  useTestAlertRule: () => ({ isPending: false, mutate: state.test, data: state.testResult }),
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
    auth.current = { role: 'admin' };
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

  it('shows a read-only user the rules without New Rule, Edit, Disable or Delete', () => {
    state.rules = [rule({})];
    const page = () =>
      renderToStaticMarkup(
        <MemoryRouter>
          <RulesTab />
        </MemoryRouter>,
      );
    let html = page();
    for (const label of ['+ New Rule', '>Edit</button>', 'Disable']) expect(html).toContain(label);
    auth.current = { role: 'viewer', feature_access: ['monitoring'] };
    html = page();
    expect(html).toContain('Uplink errors');
    expect(html).toContain('href="/monitoring/alerts?rule=4"');
    for (const label of ['+ New Rule', '>Edit</button>', 'Disable', 'Delete']) expect(html).not.toContain(label);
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

describe('RulesTab levels, reset, duration and Test', () => {
  beforeEach(() => {
    state.rules = [];
    state.modalChildren = null;
    state.testResult = undefined;
    auth.current = { role: 'admin' };
    state.create.mockReset();
    state.update.mockReset();
  });

  const deviceRule = (over: Partial<AlertRule>) =>
    rule({ metric: 'cpu', operator: '>=', value: 80, interface_scope: '', interface_match: '', ...over });

  it('offers the rule type, the critical and reset levels, the hold minutes and the Test for a device metric', () => {
    const html = renderForm(null);
    expect(html).toContain('Fires on');
    expect(html).toContain('<option value="rate_of_change">Change per minute</option>');
    expect(html).toContain('Critical level (optional)');
    expect(html).toContain('Reset level (optional)');
    expect(html).toContain('Held for (min)');
    expect(html).toContain('Test rule');
  });

  it('hides the condition extras on a per-interface rule', () => {
    const html = renderForm(rule({}));
    expect(html).not.toContain('Fires on');
    expect(html).not.toContain('Critical level');
    expect(html).not.toContain('Held for');
    expect(html).not.toContain('Test rule');
  });

  it('hides the operator and levels of a no-data rule', () => {
    const html = renderForm(deviceRule({ rule_type: 'no_data' }));
    expect(html).not.toContain('>Operator</label>');
    expect(html).not.toContain('Critical level');
  });

  it('sends the levels, reset and duration of an edited rule', () => {
    renderForm(deviceRule({ critical_value: 95, reset_value: 70, duration_minutes: 10 }));
    submit();
    expect(state.update.mock.calls[0][0]).toMatchObject({
      data: { rule_type: 'threshold', critical_value: 95, reset_value: 70, duration_minutes: 10 },
    });
  });

  it('clears the levels of a rule on an unordered operator', () => {
    renderForm(deviceRule({ operator: '==', critical_value: 95 }));
    submit();
    expect(state.update.mock.calls[0][0]).toMatchObject({ data: { critical_value: null, reset_value: null } });
  });

  it('shows the levels and hold on the rule card', () => {
    state.rules = [deviceRule({ critical_value: 95, reset_value: 70, duration_minutes: 10 })];
    const html = renderToStaticMarkup(<MemoryRouter><RulesTab /></MemoryRouter>);
    expect(html).toContain('cpu &gt;= 80 (critical 95, reset 70)');
    expect(html).toContain('Held for 10m');
  });

  it('lists when a tested rule would have fired', () => {
    const result: AlertRuleTestResult = {
      metric: 'cpu',
      hours: 24,
      start: '2026-01-05 08:00:00+00:00',
      end: '2026-01-06 08:00:00+00:00',
      hosts: [
        {
          host_id: 1,
          hostname: 'core-1.example.com',
          samples: 288,
          firings: [{ started_at: '2026-01-05 09:00:00+00:00', ended_at: null, severity: 'critical', peak: 97, polls: 3 }],
        },
        { host_id: 2, hostname: 'edge-2.example.com', samples: 0, firings: [] },
      ],
      hosts_truncated: false,
      samples_truncated: false,
      firing_hosts: 1,
      firings: 1,
    };
    state.testResult = result;
    const html = renderToStaticMarkup(<MemoryRouter><RuleFormModal rule={deviceRule({})} onClose={() => {}} /></MemoryRouter>);
    expect(html).toContain('Would have fired 1 time on 1 device in the last 24 h');
    expect(html).toMatch(/href="\/devices\/1"[^>]*>core-1\.example\.com<\/a>/);
    expect(html).toContain('still open');
    expect(html).toContain('1 with no stored cpu values');
  });
});

describe('RulesTab compound conditions, scope and schedule', () => {
  beforeEach(() => {
    state.rules = [];
    state.modalChildren = null;
    state.testResult = undefined;
    state.update.mockReset();
    state.create.mockReset();
  });

  const deviceRule = (over: Partial<AlertRule>) =>
    rule({ metric: 'cpu', operator: '>=', value: 80, interface_scope: '', interface_match: '', ...over });
  const compound = {
    match: 'any' as const,
    groups: [{ match: 'all' as const, conditions: [{ metric: 'memory', operator: '>=', value: 90 }, { metric: 'route_count', operator: '<', value: 5 }] }],
  };

  it('offers more conditions, the site, tag and device type, and the schedule', () => {
    const html = renderForm(null);
    expect(html).toContain('More conditions (optional)');
    expect(html).toContain('+ Add condition group');
    expect(html).toContain('<option value="7">Site Alpha</option>');
    expect(html).toContain('<option value="3">core</option>');
    expect(html).toContain('Scope: Device type');
    expect(html).toContain('Active on (none checked: every day)');
    expect(html).toContain('type="time"');
  });

  it('has no more conditions on a per-interface or no-data rule', () => {
    expect(renderForm(rule({}))).not.toContain('More conditions');
    expect(renderForm(deviceRule({ rule_type: 'no_data' }))).not.toContain('More conditions');
  });

  it('shows the groups of an edited rule and sends them back with the scope and schedule', () => {
    const html = renderForm(
      deviceRule({
        conditions: compound,
        reset_value: 70,
        site_id: 7,
        tag_id: 3,
        device_type: 'arista_eos',
        schedule_days: 31,
        schedule_start: '08:00',
        schedule_end: '18:00',
        schedule_time_zone: 'Europe/Amsterdam',
      }),
    );
    expect(html).toContain('Group 1: conditions that must match');
    expect(html).toContain('A rule with more conditions resolves when the whole condition is false.');
    submit();
    expect(state.update.mock.calls[0][0]).toMatchObject({
      data: {
        conditions: compound,
        reset_value: null,
        site_id: 7,
        tag_id: 3,
        device_type: 'arista_eos',
        schedule_days: 31,
        schedule_start: '08:00',
        schedule_end: '18:00',
        schedule_time_zone: 'Europe/Amsterdam',
      },
    });
  });

  it('sends no conditions and an always-on schedule for a plain new rule', () => {
    renderForm(null);
    submit();
    expect(state.create.mock.calls[0][0]).toMatchObject({
      conditions: null,
      site_id: null,
      tag_id: null,
      device_type: '',
      schedule_days: 0,
      schedule_start: '',
      schedule_end: '',
    });
  });

  it('shows the compound condition, narrower scope and schedule on the rule card', () => {
    state.rules = [
      deviceRule({
        conditions: compound,
        site_id: 7,
        site_name: 'Site Alpha',
        tag_id: 3,
        tag_name: 'core',
        schedule_days: 31,
        schedule_start: '08:00',
        schedule_end: '18:00',
      }),
    ];
    const html = renderToStaticMarkup(<MemoryRouter><RulesTab /></MemoryRouter>);
    expect(html).toContain('cpu &gt;= 80 OR (memory &gt;= 90 AND route_count &lt; 5)');
    expect(html).toContain('Site: Site Alpha · Tag: core');
    expect(html).toContain('Active Mon–Fri 08:00–18:00 UTC');
  });
});

describe('RulesTab escalation policy', () => {
  beforeEach(() => {
    state.modalChildren = null;
    state.create.mockReset();
    state.update.mockReset();
  });

  const deviceRule = (over: Partial<AlertRule>) =>
    rule({ metric: 'cpu', operator: '>=', value: 80, interface_scope: '', interface_match: '', ...over });

  it('offers the default and each policy', () => {
    const html = renderForm(null);
    expect(html).toContain('Escalation policy');
    expect(html).toContain('<option value="" selected="">Default (Network)</option>');
    expect(html).toContain('<option value="2">Core paging</option>');
  });

  it('sends the policy of an edited rule, and null for the default', () => {
    renderForm(deviceRule({ escalation_policy_id: 2 }));
    submit();
    expect(state.update.mock.calls[0][0]).toMatchObject({ data: { escalation_policy_id: 2 } });
    state.update.mockReset();
    renderForm(deviceRule({ escalation_policy_id: null }));
    submit();
    expect(state.update.mock.calls[0][0]).toMatchObject({ data: { escalation_policy_id: null } });
  });
});
