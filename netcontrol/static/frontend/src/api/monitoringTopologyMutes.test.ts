// Tests of the topology mute API helpers: the outages query string and what
// a mute (single or bulk) refreshes.
import { QueryClient } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';

import { invalidateTopologyMutes, topologyOutagesQuery } from './monitoring';

describe('topologyOutagesQuery', () => {
  it('asks for the muted entities too unless told not to', () => {
    expect(topologyOutagesQuery()).toBe('days=7&limit=200&include_muted=true');
    expect(topologyOutagesQuery({ includeMuted: true })).toContain('include_muted=true');
  });

  it('carries the filters, the limit and include_muted=false', () => {
    const params = new URLSearchParams(
      topologyOutagesQuery({ provider: 'meraki', orgRef: 7, entityType: 'tunnel', days: 30, limit: 50, includeMuted: false }),
    );
    expect(Object.fromEntries(params)).toEqual({
      provider: 'meraki',
      org_ref: '7',
      entity_type: 'tunnel',
      days: '30',
      limit: '50',
      include_muted: 'false',
    });
  });
});

describe('invalidateTopologyMutes', () => {
  it('refreshes the outages list along with the summary, the entity detail, the Dashboard and the Meraki alerts', async () => {
    const qc = new QueryClient();
    const keys = [
      ['topology-availability-summary', null, null, null, 7],
      ['topology-availability-outages', null, null, null, null, 7, 200, false],
      ['topology-availability-transitions', null, null, null, null, 7, 500],
      ['topology-entity-detail', 'meraki', 7, 'tunnel', 'vpn:peer>1', 7],
      ['dashboard'],
      ['meraki-alerts'],
    ];
    for (const key of keys) qc.setQueryData(key, {});
    invalidateTopologyMutes(qc);
    const invalidated = qc
      .getQueryCache()
      .getAll()
      .filter((q) => q.state.isInvalidated)
      .map((q) => q.queryKey[0]);
    expect(invalidated.sort()).toEqual([
      'dashboard',
      'meraki-alerts',
      'topology-availability-outages',
      'topology-availability-summary',
      'topology-entity-detail',
    ]);
  });
});
