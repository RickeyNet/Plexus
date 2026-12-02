import { describe, expect, it } from 'vitest';

import {
  countAssignedProfiles,
  describeMerakiAssignPlan,
  merakiPairSet,
  planMerakiAssignments,
} from './merakiHelpers';

const assigned = merakiPairSet([
  { profile_id: 1, org_ref: 10 },
  { profile_id: 2, org_ref: 10 },
  { profile_id: 1, org_ref: 20 },
]);

describe('planMerakiAssignments', () => {
  it('creates every profile x organization pair not yet assigned', () => {
    const plan = planMerakiAssignments([1, 2, 3], [10, 20], assigned);
    expect(plan.existing).toBe(3);
    expect(plan.toCreate).toEqual([
      { profile_id: 2, org_ref: 20 },
      { profile_id: 3, org_ref: 10 },
      { profile_id: 3, org_ref: 20 },
    ]);
  });

  it('is empty without a profile or an organization', () => {
    expect(planMerakiAssignments([], [10], assigned)).toEqual({ toCreate: [], existing: 0 });
    expect(planMerakiAssignments([1], new Set<number>(), assigned)).toEqual({ toCreate: [], existing: 0 });
  });
});

describe('countAssignedProfiles', () => {
  it('counts the selected profiles already assigned to the organization', () => {
    expect(countAssignedProfiles(10, [1, 2, 3], assigned)).toBe(2);
    expect(countAssignedProfiles(20, new Set([2, 3]), assigned)).toBe(0);
  });
});

describe('describeMerakiAssignPlan', () => {
  const pairs = (n: number) => Array.from({ length: n }, (_, i) => ({ profile_id: i, org_ref: 1 }));

  it('asks for a selection when there is none', () => {
    expect(describeMerakiAssignPlan({ toCreate: [], existing: 0 })).toBe(
      'Select at least one profile and one organization.',
    );
  });

  it('states what is created and what is left alone', () => {
    expect(describeMerakiAssignPlan({ toCreate: pairs(6), existing: 2 })).toBe(
      'Creates 6 assignments. 2 already exist and are left as they are.',
    );
    expect(describeMerakiAssignPlan({ toCreate: pairs(1), existing: 1 })).toBe(
      'Creates 1 assignment. 1 already exists and is left as it is.',
    );
    expect(describeMerakiAssignPlan({ toCreate: pairs(4), existing: 0 })).toBe('Creates 4 assignments.');
  });

  it('says nothing is created when every pair exists', () => {
    expect(describeMerakiAssignPlan({ toCreate: [], existing: 3 })).toBe(
      'Nothing to create: 3 already exist and are left as they are.',
    );
  });
});
