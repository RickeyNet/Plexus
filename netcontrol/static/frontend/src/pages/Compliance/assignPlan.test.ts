import { describe, expect, it } from 'vitest';

import {
  assignedNote,
  assignedPairSet,
  countAssignedProfiles,
  describeAssignPlan,
  planAssignments,
} from './assignPlan';

const assigned = assignedPairSet(
  [
    { profile_id: 1, group_id: 10 },
    { profile_id: 2, group_id: 10 },
    { profile_id: 1, group_id: 20 },
  ],
  (a) => a.group_id,
);

describe('planAssignments', () => {
  it('creates every profile x target pair not yet assigned', () => {
    const plan = planAssignments([1, 2, 3], [10, 20], assigned);
    expect(plan.existing).toBe(3);
    expect(plan.toCreate).toEqual([
      { profile_id: 2, target_id: 20 },
      { profile_id: 3, target_id: 10 },
      { profile_id: 3, target_id: 20 },
    ]);
  });

  it('is empty without a profile or a target', () => {
    expect(planAssignments([], [10], assigned)).toEqual({ toCreate: [], existing: 0 });
    expect(planAssignments([1], new Set<number>(), assigned)).toEqual({ toCreate: [], existing: 0 });
  });

  it('keys the existing pairs on the target the caller names', () => {
    const meraki = assignedPairSet([{ profile_id: 1, org_ref: 7 }], (a) => a.org_ref);
    expect(planAssignments([1], [7, 8], meraki)).toEqual({
      toCreate: [{ profile_id: 1, target_id: 8 }],
      existing: 1,
    });
  });
});

describe('countAssignedProfiles', () => {
  it('counts the selected profiles already assigned to the target', () => {
    expect(countAssignedProfiles(10, [1, 2, 3], assigned)).toBe(2);
    expect(countAssignedProfiles(20, new Set([2, 3]), assigned)).toBe(0);
  });
});

describe('assignedNote', () => {
  it('notes a fully or partly assigned target', () => {
    expect(assignedNote(2, 2)).toBe('(already assigned)');
    expect(assignedNote(1, 3)).toBe('(1 of 3 already assigned)');
    expect(assignedNote(0, 3)).toBeNull();
    expect(assignedNote(0, 0)).toBeNull();
  });
});

describe('describeAssignPlan', () => {
  const pairs = (n: number) => Array.from({ length: n }, (_, i) => ({ profile_id: i, target_id: 1 }));

  it('asks for a selection when there is none, naming the target', () => {
    expect(describeAssignPlan({ toCreate: [], existing: 0 }, 'organization')).toBe(
      'Select at least one profile and one organization.',
    );
    expect(describeAssignPlan({ toCreate: [], existing: 0 }, 'inventory group')).toBe(
      'Select at least one profile and one inventory group.',
    );
  });

  it('states what is created and what is left alone', () => {
    expect(describeAssignPlan({ toCreate: pairs(6), existing: 2 }, 'organization')).toBe(
      'Creates 6 assignments. 2 already exist and are left as they are.',
    );
    expect(describeAssignPlan({ toCreate: pairs(1), existing: 1 }, 'organization')).toBe(
      'Creates 1 assignment. 1 already exists and is left as it is.',
    );
    expect(describeAssignPlan({ toCreate: pairs(4), existing: 0 }, 'organization')).toBe('Creates 4 assignments.');
  });

  it('says nothing is created when every pair exists', () => {
    expect(describeAssignPlan({ toCreate: [], existing: 3 }, 'inventory group')).toBe(
      'Nothing to create: 3 already exist and are left as they are.',
    );
  });
});
