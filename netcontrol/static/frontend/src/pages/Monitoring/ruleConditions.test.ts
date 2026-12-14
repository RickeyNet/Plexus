import { describe, expect, it } from 'vitest';

import { optionalNumber, ruleConditionText } from './ruleConditions';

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
});
