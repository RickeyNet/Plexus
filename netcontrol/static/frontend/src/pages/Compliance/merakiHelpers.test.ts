import { describe, expect, it } from 'vitest';

import type { ComplianceProfile } from '@/api/compliance';

import { profileHasHostRules, profileHasMerakiRules } from './merakiHelpers';

const profile = (rules: string | undefined): ComplianceProfile =>
  ({ id: 1, name: 'demo-profile', severity: 'medium', rules });

describe('profileHasMerakiRules / profileHasHostRules', () => {
  it('tells Meraki rules from the rules a host scan evaluates', () => {
    const meraki = profile('[{"name": "a", "type": "meraki", "check": "x"}]');
    const host = profile('[{"name": "b", "type": "must_contain", "pattern": "ntp"}]');
    const mixed = profile('[{"name": "a", "type": "MERAKI"}, {"name": "c", "pattern": "logging"}]');
    expect([profileHasMerakiRules(meraki), profileHasHostRules(meraki)]).toEqual([true, false]);
    expect([profileHasMerakiRules(host), profileHasHostRules(host)]).toEqual([false, true]);
    expect([profileHasMerakiRules(mixed), profileHasHostRules(mixed)]).toEqual([true, true]);
  });

  it('finds neither in an empty or unreadable rule list', () => {
    for (const rules of [undefined, '[]', 'not json', '{"type": "meraki"}']) {
      expect([profileHasMerakiRules(profile(rules)), profileHasHostRules(profile(rules))]).toEqual([false, false]);
    }
  });
});
