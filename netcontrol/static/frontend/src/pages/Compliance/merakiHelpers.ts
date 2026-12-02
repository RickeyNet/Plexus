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

/** True when a profile carries at least one rule of type "meraki". */
export function profileHasMerakiRules(profile: ComplianceProfile): boolean {
  try {
    const rules = JSON.parse(profile.rules || '[]') as { type?: string }[];
    return Array.isArray(rules) && rules.some((r) => (r?.type || '').toLowerCase() === 'meraki');
  } catch {
    return false;
  }
}

/** A profile / organization pair of a Meraki assignment. */
export interface MerakiPair {
  profile_id: number;
  org_ref: number;
}

function pairKey(profileId: number, orgRef: number): string {
  return `${profileId}:${orgRef}`;
}

/** Lookup set of the profile / organization pairs already assigned. */
export function merakiPairSet(existing: readonly MerakiPair[]): Set<string> {
  return new Set(existing.map((a) => pairKey(a.profile_id, a.org_ref)));
}

/** How many of the given profiles are already assigned to one organization. */
export function countAssignedProfiles(
  orgRef: number,
  profileIds: Iterable<number>,
  assigned: ReadonlySet<string>,
): number {
  let n = 0;
  for (const p of profileIds) if (assigned.has(pairKey(p, orgRef))) n++;
  return n;
}

/**
 * Every selected profile x selected organization pair split into the ones a
 * bulk assign would create and the count that already exist.
 */
export function planMerakiAssignments(
  profileIds: Iterable<number>,
  orgRefs: Iterable<number>,
  assigned: ReadonlySet<string>,
): { toCreate: MerakiPair[]; existing: number } {
  const orgs = [...orgRefs];
  const toCreate: MerakiPair[] = [];
  let existing = 0;
  for (const profile_id of profileIds) {
    for (const org_ref of orgs) {
      if (assigned.has(pairKey(profile_id, org_ref))) existing++;
      else toCreate.push({ profile_id, org_ref });
    }
  }
  return { toCreate, existing };
}

/** The sentence stating what a bulk assign of the current selection will do. */
export function describeMerakiAssignPlan(plan: { toCreate: readonly MerakiPair[]; existing: number }): string {
  const n = plan.toCreate.length;
  if (n === 0 && plan.existing === 0) return 'Select at least one profile and one organization.';
  const kept =
    plan.existing === 1
      ? '1 already exists and is left as it is.'
      : `${plan.existing} already exist and are left as they are.`;
  if (n === 0) return `Nothing to create: ${kept}`;
  const creates = `Creates ${n} assignment${n === 1 ? '' : 's'}.`;
  return plan.existing > 0 ? `${creates} ${kept}` : creates;
}
