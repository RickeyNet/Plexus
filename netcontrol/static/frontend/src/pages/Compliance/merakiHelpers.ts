import type { ComplianceProfile } from '@/api/compliance';

/** Display label of a Meraki compliance target kind. */
export const MERAKI_KIND_LABEL: Record<string, string> = {
  org: 'Organization',
  network: 'Network',
  device: 'Switch',
  ssid: 'SSID',
};

/** The same labels, abbreviated where they appear as a badge in a table row. */
export const MERAKI_KIND_SHORT_LABEL: Record<string, string> = { ...MERAKI_KIND_LABEL, org: 'Org' };

/** The rule types of a profile ("must_contain" when a rule names none); none when its rules do not parse. */
function profileRuleTypes(profile: ComplianceProfile): string[] {
  try {
    const rules = JSON.parse(profile.rules || '[]') as { type?: string }[];
    if (!Array.isArray(rules)) return [];
    return rules.map((r) => (r?.type || 'must_contain').toLowerCase());
  } catch {
    return [];
  }
}

/** True when a profile carries at least one rule of type "meraki". */
export function profileHasMerakiRules(profile: ComplianceProfile): boolean {
  return profileRuleTypes(profile).includes('meraki');
}

/** True when a profile carries at least one rule a host scan evaluates (any type but "meraki"). */
export function profileHasHostRules(profile: ComplianceProfile): boolean {
  return profileRuleTypes(profile).some((t) => t !== 'meraki');
}
