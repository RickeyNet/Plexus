/**
 * Planning of a bulk compliance assign: every selected profile x every
 * selected target (an inventory group for host profiles, an organization for
 * Meraki profiles), minus the pairs that are already assigned. The server
 * skips existing pairs too; this only tells the user beforehand.
 */

/** A profile / target pair of an assignment. */
export interface AssignPair {
  profile_id: number;
  target_id: number;
}

function pairKey(profileId: number, targetId: number): string {
  return `${profileId}:${targetId}`;
}

/** Lookup set of the profile / target pairs already assigned. */
export function assignedPairSet<T extends { profile_id: number }>(
  existing: readonly T[],
  targetOf: (row: T) => number,
): Set<string> {
  return new Set(existing.map((a) => pairKey(a.profile_id, targetOf(a))));
}

/** How many of the given profiles are already assigned to one target. */
export function countAssignedProfiles(
  targetId: number,
  profileIds: Iterable<number>,
  assigned: ReadonlySet<string>,
): number {
  let n = 0;
  for (const p of profileIds) if (assigned.has(pairKey(p, targetId))) n++;
  return n;
}

/**
 * The "(already assigned)" / "(n of m already assigned)" remark of a target
 * in the target list; null when none of the selected profiles is assigned.
 */
export function assignedNote(already: number, selected: number): string | null {
  if (selected > 0 && already === selected) return '(already assigned)';
  if (already > 0) return `(${already} of ${selected} already assigned)`;
  return null;
}

export interface AssignPlan {
  toCreate: AssignPair[];
  /** Selected pairs that already exist. */
  existing: number;
}

/**
 * Every selected profile x selected target pair split into the ones a bulk
 * assign would create and the count that already exist.
 */
export function planAssignments(
  profileIds: Iterable<number>,
  targetIds: Iterable<number>,
  assigned: ReadonlySet<string>,
): AssignPlan {
  const targets = [...targetIds];
  const toCreate: AssignPair[] = [];
  let existing = 0;
  for (const profile_id of profileIds) {
    for (const target_id of targets) {
      if (assigned.has(pairKey(profile_id, target_id))) existing++;
      else toCreate.push({ profile_id, target_id });
    }
  }
  return { toCreate, existing };
}

/**
 * The sentence stating what a bulk assign of the current selection will do;
 * `targetNoun` names one target ("organization", "inventory group").
 */
export function describeAssignPlan(
  plan: { toCreate: readonly AssignPair[]; existing: number },
  targetNoun: string,
): string {
  const n = plan.toCreate.length;
  if (n === 0 && plan.existing === 0) return `Select at least one profile and one ${targetNoun}.`;
  const kept =
    plan.existing === 1
      ? '1 already exists and is left as it is.'
      : `${plan.existing} already exist and are left as they are.`;
  if (n === 0) return `Nothing to create: ${kept}`;
  const creates = `Creates ${n} assignment${n === 1 ? '' : 's'}.`;
  return plan.existing > 0 ? `${creates} ${kept}` : creates;
}
