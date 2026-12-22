// Test data of the integrations panel tests: invented Meraki tunnels to a
// partner VPN peer, one per branch network, in the summary's entity shape.

import type { TopologyAvailabilityEntity } from '@/api/monitoring';

/** The tunnel of branch `n`, down and not muted unless `over` says otherwise. */
export function tunnelEntity(n: number, over: Partial<TopologyAvailabilityEntity> = {}): TopologyAvailabilityEntity {
  return {
    provider: 'meraki',
    org_ref: 7,
    org_name: 'Example Org',
    entity_type: 'tunnel',
    entity_id: `vpn:peer>${n}`,
    name: `Branch-${n} - Partner VPN`,
    site: `Branch-${n}`,
    model: '',
    host_id: null,
    raw_status: 'down',
    missing: false,
    current_state: 'down',
    last_change: null,
    first_seen: null,
    last_seen: null,
    outage_count: 1,
    uptime_pct: 0,
    up_seconds: 0,
    degraded_seconds: 0,
    down_seconds: 3600,
    unknown_seconds: 0,
    muted: false,
    mute: null,
    ...over,
  };
}

/** The fields of a mute an entity row carries, without its id and scope. */
export const MUTE_FIELDS = { reason: 'Peer not configured', created_by: 'alice', created_at: '2026-12-01 10:00:00' };
