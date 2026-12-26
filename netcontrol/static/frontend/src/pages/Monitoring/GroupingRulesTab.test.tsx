// Configure > Rules, Kind Grouping rules: the list and its write controls, the
// form and what a test shows. Rendered without a DOM; the API hooks are mocked
// with invented data.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { GroupingRule, GroupingTestResult } from '@/api/groupingRules';

import { GroupingRuleModal } from './GroupingRuleModal';
import {
  EMPTY_GROUPING_RULE_FORM,
  bodyFromGroupingRuleForm,
  formFromGroupingRule,
  sameGroupingRule,
} from './groupingRules';
import { GroupingRulesTab } from './GroupingRulesTab';
import { GroupingTestResults } from './GroupingTestResults';

const { mutation, state } = vi.hoisted(() => ({
  mutation: () => ({ mutate: () => {}, mutateAsync: async () => ({}), isPending: false }),
  state: { rules: [] as unknown[], auth: {} as Record<string, unknown> },
}));

vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
// The real Modal portals into document.body, which the node test environment has none of.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer }: { children: ReactNode; footer?: ReactNode }) => <div>{children}{footer}</div>,
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/groupingRules', () => ({
  useGroupingRules: () => ({ isPending: false, data: state.rules, error: null }),
  useCreateGroupingRule: mutation,
  useUpdateGroupingRule: mutation,
  useEnableGroupingRule: mutation,
  useDeleteGroupingRule: mutation,
  useTestGroupingRule: mutation,
}));

const RULE: GroupingRule = {
  id: 3,
  title: 'Uplink lost',
  alert_a: 'interface_down',
  alert_b: 'bgp_down',
  relation: 'linked_devices',
  window_minutes: 10,
  enabled: true,
  created_by: 'operator',
};

const RESULT: GroupingTestResult = {
  days: 7,
  alerts_a: 4,
  alerts_b: 2,
  alert_count: 3,
  group_count: 2,
  truncated: false,
  groups: [
    {
      title: 'Uplink lost',
      opened_at: '2026-12-14 10:00:00',
      severity: 'critical',
      hosts: 2,
      alert_count: 3,
      alerts: [
        { id: 11, host_id: 3, hostname: 'edge-1', metric: 'interface_down', alert_type: 'threshold', rule_name: '', message: 'Port 1 is down', created_at: '2026-12-14 09:59:00' },
      ],
    },
  ],
};

const tab = () => renderToStaticMarkup(<GroupingRulesTab />);
const results = (result: GroupingTestResult) =>
  renderToStaticMarkup(<MemoryRouter><GroupingTestResults rule={RULE} result={result} /></MemoryRouter>);

beforeEach(() => {
  state.rules = [RULE, { ...RULE, id: 4, title: 'Power lost', enabled: false }];
  state.auth = { role: 'admin' };
});

describe('GroupingRulesTab', () => {
  it('lists each rule with the controls to change it', () => {
    const html = tab();
    for (const text of [
      'aria-label="Grouping rules"', 'Uplink lost', 'interface_down and bgp_down', 'On linked devices', '10 min',
      '(off)', 'Turn off', 'Turn on', 'aria-label="Edit Uplink lost"', 'Delete', '+ New Grouping Rule',
    ]) expect(html).toContain(text);
  });

  it.each([
    ['a viewer', { role: 'user', feature_access: ['monitoring'] }],
    ['a user limited to some devices', { role: 'user', feature_access: ['monitoring', 'monitoring.write'], object_scope: { restricted: true, write_group_ids: [2] } }],
  ])('shows %s the rules and no write control', (_who, auth) => {
    state.auth = auth;
    const html = tab();
    expect(html).toContain('Uplink lost');
    expect(html).not.toContain('<button');
  });

  it('says so when there is none', () => {
    state.rules = [];
    expect(tab()).toContain('No grouping rules');
  });
});

describe('GroupingRuleModal', () => {
  it('starts a new rule empty, on the same device within 5 minutes', () => {
    const html = renderToStaticMarkup(<GroupingRuleModal rule={null} onClose={() => {}} />);
    for (const text of ['Incident title', 'First alert', 'Second alert', 'value="5"', '>Test<', 'Create Rule']) expect(html).toContain(text);
    expect(html).toMatch(/<option value="same_device" selected="">/);
    expect(html).not.toContain('Test result');
  });

  it('fills in the rule being edited', () => {
    const html = renderToStaticMarkup(<GroupingRuleModal rule={RULE} onClose={() => {}} />);
    for (const text of ['value="Uplink lost"', 'value="interface_down"', 'value="bgp_down"', 'value="10"', 'Save Rule']) expect(html).toContain(text);
    expect(html).toMatch(/<option value="linked_devices" selected="">/);
  });

  it('sends only the fields of a rule, trimmed', () => {
    expect(bodyFromGroupingRuleForm(formFromGroupingRule(RULE))).toEqual({
      title: 'Uplink lost', alert_a: 'interface_down', alert_b: 'bgp_down', relation: 'linked_devices', window_minutes: 10,
    });
    expect(bodyFromGroupingRuleForm({ ...EMPTY_GROUPING_RULE_FORM, title: ' Uplink ' }).title).toBe('Uplink');
  });

  it('drops a test answer once the form says something else', () => {
    const body = bodyFromGroupingRuleForm(formFromGroupingRule(RULE));
    expect(sameGroupingRule(undefined, body)).toBe(false);
    expect(sameGroupingRule({ ...body }, body)).toBe(true);
    expect(sameGroupingRule(body, { ...body, window_minutes: 11 })).toBe(false);
  });
});

describe('GroupingTestResults', () => {
  it('lists the incidents the last 7 days would have made', () => {
    const html = results(RESULT);
    for (const text of [
      '3 alerts would have been grouped into 2 incidents', 'interface_down: 4 alerts', 'bgp_down: 2 alerts', 'Uplink lost',
      '3 alerts on 2 devices', 'edge-1', 'Port 1 is down', '2 more not shown', 'Showing the newest 1 of 2 incidents',
    ]) expect(html).toContain(text);
    expect(html).not.toContain('Check the spelling');
  });

  it('says when nothing would be grouped, a name matched nothing or not all was read', () => {
    const html = results({ ...RESULT, alerts_b: 0, alert_count: 0, group_count: 0, groups: [], truncated: true });
    expect(html).toContain('nothing would have been grouped');
    expect(html).toContain('goes by bgp_down. Check the spelling.');
    expect(html).toContain('only the newest were tested');
  });
});
