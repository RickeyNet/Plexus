import { describe, expect, it } from 'vitest';

import type { MerakiFloorSource } from '@/api/apPlanner';
import type { GeoApSource } from '@/api/floorPlan';

import { linkForFloor, linkStatusText, networkNamed, preferredNetwork } from './syncSource';

const SOURCES: MerakiFloorSource[] = [
  {
    org_ref: 1,
    org_name: 'Example Org',
    snapshot_at: '2026-12-01T10:00:00',
    networks: [
      { id: 'L_100', name: 'Branch North', ap_count: 4 },
      { id: 'L_101', name: 'HQ', ap_count: 30 },
    ],
  },
  { org_ref: 2, org_name: 'Example Lab', snapshot_at: null, networks: [{ id: 'L_200', name: 'hq ', ap_count: 1 }] },
];

function link(id: number, org_ref: number, network_id: string): GeoApSource {
  return {
    id,
    org_ref,
    org_name: 'Example Org',
    network_id,
    network_name: `Network ${network_id}`,
    fallback_floor_id: null,
    read_radios: true,
    auto_sync: true,
    last_synced_at: null,
    last_status: '',
    last_message: '',
  };
}

describe('linkForFloor', () => {
  const a = link(1, 1, 'L_100');
  const b = link(2, 1, 'L_101');

  it("runs the link of the floor's own network", () => {
    expect(linkForFloor([a, b], { org_ref: 1, network_id: 'L_101' })).toBe(b);
  });

  it("falls back to the site's only link", () => {
    expect(linkForFloor([a], null)).toBe(a);
    expect(linkForFloor([a], { org_ref: 2, network_id: 'L_200' })).toBe(a);
  });

  it('leaves the choice to the user with several links and no match, and finds none without links', () => {
    expect(linkForFloor([a, b], null)).toBeNull();
    expect(linkForFloor([a, b], { org_ref: 2, network_id: 'L_100' })).toBeNull();
    expect(linkForFloor([], { org_ref: 1, network_id: 'L_100' })).toBeNull();
  });
});

describe('linkStatusText', () => {
  it('names the last sync result', () => {
    expect(linkStatusText({ last_status: '' })).toBe('Not synced yet');
    expect(linkStatusText({ last_status: 'partial' })).toBe('Completed with warnings');
    expect(linkStatusText({ last_status: 'failed' })).toBe('Failed');
  });
});

describe('networkNamed', () => {
  it('finds the one network named like the site', () => {
    expect(networkNamed(SOURCES, 'branch north')).toEqual({ org_ref: 1, network_id: 'L_100' });
  });

  it('gives up when no network or several match', () => {
    expect(networkNamed(SOURCES, 'HQ')).toBeNull();
    expect(networkNamed(SOURCES, 'Warehouse')).toBeNull();
    expect(networkNamed(SOURCES, '')).toBeNull();
    expect(networkNamed(undefined, 'HQ')).toBeNull();
  });
});

describe('preferredNetwork', () => {
  it("starts on the floor's own network, ahead of the one named like the site", () => {
    expect(preferredNetwork(SOURCES, { org_ref: 1, network_id: 'L_101' }, 'Branch North')).toEqual({
      org_ref: 1,
      network_id: 'L_101',
    });
  });

  it('falls back to the name when the floor has no network or no source lists it', () => {
    expect(preferredNetwork(SOURCES, null, 'Branch North')).toEqual({ org_ref: 1, network_id: 'L_100' });
    expect(preferredNetwork(SOURCES, { org_ref: 1, network_id: 'L_999' }, 'Branch North')).toEqual({
      org_ref: 1,
      network_id: 'L_100',
    });
    expect(preferredNetwork(SOURCES, { org_ref: 9, network_id: 'L_100' }, 'Warehouse')).toBeNull();
    expect(preferredNetwork(undefined, { org_ref: 1, network_id: 'L_100' }, 'HQ')).toBeNull();
  });
});
