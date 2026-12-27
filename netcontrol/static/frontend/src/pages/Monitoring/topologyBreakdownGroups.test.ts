import { describe, expect, it } from 'vitest';

import { groupRulePrefill, topologyBreakdown } from './topologyBreakdownGroups';
import { tunnelEntity } from './topologyEntitiesTesting';
import { EMPTY_RULE_FORM } from './topologyRules';

// Down items at two sites and of two types, none of them inventory hosts.
const ITEMS = [
  tunnelEntity(1, { site: 'North' }),
  tunnelEntity(2, { site: 'North', entity_type: 'device' }),
  tunnelEntity(3, { site: 'North' }),
  tunnelEntity(4, { site: 'South' }),
  tunnelEntity(5, { site: 'South', current_state: 'up', alerting: true }),
  // Neither down nor alerting, or silent already: in no count.
  tunnelEntity(6, { site: 'South', current_state: 'up' }),
  tunnelEntity(7, { site: 'South', muted: true }),
];

describe('topologyBreakdown', () => {
  it('counts one group per site and per type, the largest first', () => {
    const counts = (by: 'site' | 'type') => topologyBreakdown(ITEMS, by).map((g) => [g.name, g.count]);
    expect(counts('site')).toEqual([['North', 3], ['South', 2]]);
    expect(counts('type').map(([, n]) => n)).toEqual([4, 1]);
  });

  it("fills the rule form with the group's site or type", () => {
    const [north] = topologyBreakdown(ITEMS, 'site');
    expect(groupRulePrefill(EMPTY_RULE_FORM, north).values).toEqual({ ...EMPTY_RULE_FORM, site: 'North' });
    const [largest] = topologyBreakdown(ITEMS, 'type');
    expect(groupRulePrefill(EMPTY_RULE_FORM, largest).values).toEqual({ ...EMPTY_RULE_FORM, entity_type: 'tunnel' });
  });

  it('offers no rule for items with no site reported', () => {
    expect(topologyBreakdown([tunnelEntity(1, { site: '' })], 'site')[0].conditions).toBeNull();
  });
});
