import { describe, expect, it } from 'vitest';

import type { ApPlacement, PendingAps } from '@/api/apPlanner';
import { ApiError } from '@/api/client';

import { floorMoveError, isPendingAp, newApsNote, otherFloorsPending, splitPending } from './pending';

function ap(id: number, over: Partial<ApPlacement> = {}): ApPlacement {
  return {
    id,
    floor_id: 4,
    org_ref: 1,
    serial: `Q2XX-AAAA-000${id}`,
    name: `AP-Hall-0${id}`,
    vendor_name: `AP-Hall-0${id}`,
    name_state: 'same',
    model: 'MR46',
    mac: '',
    x_pct: 0.5,
    y_pct: 0.5,
    position_source: 'vendor',
    locked: false,
    needs_review: false,
    lat: null,
    lng: null,
    radios: [],
    observed: [],
    observed_at: null,
    rf_profile: '',
    notes: '',
    status: '',
    clients: null,
    utilization: [],
    created_at: '2026-12-01T10:00:00',
    updated_at: '2026-12-01T10:00:00',
    ...over,
  };
}

describe('isPendingAp', () => {
  it('counts a new AP, and an imported AP not placed and not put aside by hand', () => {
    expect(isPendingAp(ap(1, { needs_review: true }))).toBe(true);
    expect(isPendingAp(ap(1, { needs_review: true, locked: true }))).toBe(true);
    expect(isPendingAp(ap(2, { x_pct: null, y_pct: null }))).toBe(true);
  });

  it('leaves out placed, locked and planned APs', () => {
    expect(isPendingAp(ap(3))).toBe(false);
    expect(isPendingAp(ap(4, { x_pct: null, y_pct: null, locked: true }))).toBe(false);
    expect(isPendingAp(ap(5, { x_pct: null, y_pct: null, org_ref: null }))).toBe(false);
  });
});

describe('splitPending', () => {
  it('puts the new ones first, then the unplaced, and keeps the rest in order', () => {
    const list = [ap(1), ap(2, { x_pct: null }), ap(3, { needs_review: true }), ap(4)];
    const { pending, rest } = splitPending(list);
    expect(pending.map((a) => a.id)).toEqual([3, 2]);
    expect(rest.map((a) => a.id)).toEqual([1, 4]);
  });
});

describe('otherFloorsPending', () => {
  const pending: PendingAps = {
    total: 4,
    sites: [
      {
        site_id: 3,
        site_name: 'Example Campus',
        count: 4,
        floor_id: 4,
        aps: [
          { id: 1, floor_id: 4, floor_name: 'Level 1', name: 'AP-Hall-01', reason: 'new' },
          { id: 2, floor_id: 5, floor_name: 'Level 2', name: 'AP-Hall-02', reason: 'new' },
          { id: 3, floor_id: 6, floor_name: 'Level 3', name: 'AP-Hall-03', reason: 'unplaced' },
          { id: 4, floor_id: 5, floor_name: 'Level 2', name: 'AP-Hall-04', reason: 'unplaced' },
        ],
      },
    ],
  };

  it("counts the site's pending APs off the open floor and names their floors once", () => {
    expect(otherFloorsPending(pending, 3, 4, 1)).toEqual({
      count: 3,
      floors: [
        { floor_id: 5, floor_name: 'Level 2' },
        { floor_id: 6, floor_name: 'Level 3' },
      ],
    });
  });

  it('does not count the open floor when its AP was placed since the list was read', () => {
    // The site count still has the open floor's AP the list names.
    expect(otherFloorsPending(pending, 3, 4, 0)?.count).toBe(3);
    expect(otherFloorsPending({ ...pending, sites: [{ ...pending.sites[0], count: 1 }] }, 3, 4, 1)?.count).toBe(3);
  });

  it('says nothing for a site with nothing pending elsewhere or not listed', () => {
    const onlyHere: PendingAps = { total: 1, sites: [{ ...pending.sites[0], count: 1, aps: [pending.sites[0].aps[0]] }] };
    expect(otherFloorsPending(onlyHere, 3, 4, 1)).toBeNull();
    expect(otherFloorsPending(pending, 9, 4, 0)).toBeNull();
    expect(otherFloorsPending(undefined, 3, 4, 0)).toBeNull();
  });
});

describe('floorMoveError', () => {
  it('names the serial clash on the target floor', () => {
    expect(floorMoveError(new ApiError(409, {}, 'Conflict'))).toBe('An AP with this serial is already on that floor.');
    expect(floorMoveError(new ApiError(403, {}, 'Forbidden'))).toBe('You may not change that floor.');
    expect(floorMoveError(new Error('Floor not found'))).toBe('Not moved: Floor not found');
  });
});

describe('newApsNote', () => {
  it('says the added APs are marked New on a re-import, and not on a first import', () => {
    expect(newApsNote(true)).toBe('marked New: they need a location');
    expect(newApsNote(false)).toBe('first import of this network: none is marked New');
  });
});
