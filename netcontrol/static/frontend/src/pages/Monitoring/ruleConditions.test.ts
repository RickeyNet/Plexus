import { describe, expect, it } from 'vitest';

import {
  conditionsPayload,
  groupDrafts,
  narrowScopeText,
  newGroup,
  optionalNumber,
  ruleConditionText,
  scheduleText,
} from './ruleConditions';

describe('ruleConditions', () => {
  it('reads an empty level as none', () => {
    expect(optionalNumber('')).toBeNull();
    expect(optionalNumber(' 70 ')).toBe(70);
    expect(optionalNumber('x')).toBeNull();
  });

  it('describes each rule type', () => {
    const base = { metric: 'cpu', operator: '>=', value: 80 };
    expect(ruleConditionText(base)).toBe('cpu >= 80');
    expect(ruleConditionText({ ...base, rule_type: 'rate_of_change', critical_value: 20 })).toBe(
      'cpu change/min >= 80 (critical 20)',
    );
    expect(ruleConditionText({ ...base, rule_type: 'no_data' })).toBe('no cpu value read');
  });

  it('joins compound conditions with AND / OR', () => {
    const base = { metric: 'cpu', operator: '>=', value: 80 };
    const conditions = {
      match: 'all' as const,
      groups: [
        { match: 'any' as const, conditions: [{ metric: 'memory', operator: '>=', value: 90 }, { metric: 'uptime', operator: '<', value: 300 }] },
        { match: 'all' as const, conditions: [{ metric: 'route_count', operator: '<', value: 5 }] },
      ],
    };
    expect(ruleConditionText({ ...base, conditions })).toBe(
      'cpu >= 80 AND (memory >= 90 OR uptime < 300) AND route_count < 5',
    );
    expect(ruleConditionText({ ...base, conditions: null })).toBe('cpu >= 80');
  });

  it('turns edited groups into the API shape and back', () => {
    expect(conditionsPayload('all', [])).toBeNull();
    const drafts = [{ ...newGroup(), conditions: [{ metric: 'memory', operator: '>', value: '' }] }];
    const payload = conditionsPayload('any', drafts);
    expect(payload).toEqual({ match: 'any', groups: [{ match: 'all', conditions: [{ metric: 'memory', operator: '>', value: 0 }] }] });
    expect(groupDrafts(payload)[0].conditions[0].value).toBe('0');
  });

  it('describes the schedule and the narrower scope', () => {
    expect(scheduleText({})).toBe('');
    expect(scheduleText({ schedule_days: 127 })).toBe('');
    expect(scheduleText({ schedule_days: 0b0011111 })).toBe('Mon–Fri');
    expect(scheduleText({ schedule_days: 0b1000001, schedule_start: '22:00', schedule_end: '06:00', schedule_time_zone: 'Europe/Amsterdam' })).toBe(
      'Mon, Sun 22:00–06:00 Europe/Amsterdam',
    );
    expect(scheduleText({ schedule_start: '09:00', schedule_end: '17:00' })).toBe('Every day 09:00–17:00 UTC');
    expect(narrowScopeText({})).toBe('');
    expect(narrowScopeText({ site_id: 2, site_name: null, device_type: 'cisco_ios' })).toBe('Site: removed site · Type: cisco_ios');
  });
});
