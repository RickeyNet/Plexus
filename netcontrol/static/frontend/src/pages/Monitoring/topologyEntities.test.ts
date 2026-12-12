// Tests of the integrations panel helpers: row key, search, what a selection
// mutes or unmutes, the bulk limit note and the Outages empty text.
import { describe, expect, it } from 'vitest';

import {
  bulkLimitNote,
  canChangeMute,
  matchesEntitySearch,
  outagesEmptyMessage,
  parseTopologyEntityKey,
  selectionActions,
  topologyEntityKey,
  topologyEntityPath,
  topologyEntityReasons,
  withEntityParam,
} from './topologyEntities';
import { MUTE_FIELDS as MUTE, tunnelEntity as tunnel } from './topologyEntitiesTesting';

describe('topologyEntityKey', () => {
  it('joins provider, org_ref, type and id', () => {
    expect(topologyEntityKey(tunnel(3))).toBe('meraki:7:tunnel:vpn:peer>3');
  });
});

describe('the entity detail URL', () => {
  it('parses its own key back, a cloud id with colons kept whole', () => {
    const e = { provider: 'aws', org_ref: -1, entity_type: 'vpn_connection', entity_id: 'arn:aws:ec2:vpn-0abc' };
    expect(parseTopologyEntityKey(topologyEntityKey(e))).toEqual(e);
    expect(parseTopologyEntityKey(topologyEntityKey(tunnel(3)))).toEqual({
      provider: 'meraki',
      org_ref: 7,
      entity_type: 'tunnel',
      entity_id: 'vpn:peer>3',
    });
  });

  it('refuses what is not a key', () => {
    for (const bad of [null, '', 'meraki', 'meraki:x:tunnel:1', 'Meraki:7:tunnel:1', 'meraki:7:tunnel:', `meraki:7:tunnel:${'x'.repeat(501)}`]) {
      expect(parseTopologyEntityKey(bad)).toBeNull();
    }
  });

  it('opens on Integrations with the period when given, and keeps the page filters', () => {
    expect(topologyEntityPath(tunnel(3))).toBe('/monitoring/availability/integrations?entity=meraki%3A7%3Atunnel%3Avpn%3Apeer%3E3');
    expect(topologyEntityPath(tunnel(3), 30)).toContain('&days=30');
    expect(withEntityParam('?state=down', tunnel(3))).toBe('?state=down&entity=meraki%3A7%3Atunnel%3Avpn%3Apeer%3E3');
  });
});

describe('topologyEntityReasons', () => {
  it('says nothing of an entity that is up', () => {
    expect(topologyEntityReasons(tunnel(1, { current_state: 'up', raw_status: 'up' }))).toEqual([]);
  });

  it('names what the vendor reports and since when, for every provider alike', () => {
    for (const [provider, label] of [['meraki', 'Meraki'], ['cato', 'Cato'], ['aws', 'AWS']]) {
      const [line] = topologyEntityReasons(tunnel(1, { provider, raw_status: 'offline', last_change: '2026-12-01 10:00:00' }));
      expect(line).toMatch(new RegExp(`^${label} reports the tunnel "offline": down since `));
    }
  });

  it('names the root cause, a missing collection and a missed SLA target', () => {
    const reasons = topologyEntityReasons(
      tunnel(1, { behind: { keys: ['device:d1'], names: ['hq-mx'], hosts: [] }, sla_status: 'breach' }),
    );
    expect(reasons).toContain('Down behind hq-mx, which is down: the alert is raised there');
    expect(reasons).toContain('An SLA target is breached');
    const missing = topologyEntityReasons(tunnel(1, { missing: true, current_state: 'unknown', last_seen: null }));
    expect(missing).toEqual(['Not in the last Meraki collection, so its state is unknown']);
  });
});

describe('matchesEntitySearch', () => {
  it('matches name, site or organization, in any case', () => {
    const e = tunnel(12);
    expect(matchesEntitySearch(e, 'partner vpn')).toBe(true);
    expect(matchesEntitySearch(e, 'BRANCH-12')).toBe(true);
    expect(matchesEntitySearch(e, 'example org')).toBe(true);
    expect(matchesEntitySearch(e, 'Branch-13')).toBe(false);
  });

  it('matches everything with a blank search', () => {
    expect(matchesEntitySearch(tunnel(1), '')).toBe(true);
    expect(matchesEntitySearch(tunnel(1), '   ')).toBe(true);
  });
});

describe('canChangeMute', () => {
  const writable = (hostId: number | null) => hostId === 50;
  const siteMute = { ...MUTE, id: 40, scope: 'site' as const, site: 'Branch-2' };

  it('needs the monitoring write permission', () => {
    expect(canChangeMute(tunnel(1), { canWrite: false, restricted: false, canWriteHost: () => true })).toBe(false);
    expect(canChangeMute(tunnel(1), { canWrite: true, restricted: false, canWriteHost: () => false })).toBe(true);
  });
  it('limits a scoped account to entities of hosts it may change that no site mute covers', () => {
    const access = { canWrite: true, restricted: true, canWriteHost: writable };
    expect(canChangeMute(tunnel(1, { host_id: 50 }), access)).toBe(true);
    expect(canChangeMute(tunnel(1, { host_id: 40 }), access)).toBe(false);
    expect(canChangeMute(tunnel(1), access)).toBe(false);
    expect(canChangeMute(tunnel(2, { host_id: 50, muted: true, mute: siteMute }), access)).toBe(false);
    expect(canChangeMute(tunnel(2, { host_id: 50, muted: true, mute: { ...siteMute, scope: 'entity' } }), access)).toBe(true);
  });
});

describe('selectionActions', () => {
  it('splits the selection into rows to mute and mutes to delete, each mute once', () => {
    const siteMute = { ...MUTE, id: 40, scope: 'site' as const, site: 'Branch-2' };
    const rows = [
      tunnel(1),
      tunnel(2, { muted: true, mute: siteMute }),
      tunnel(3, { muted: true, mute: siteMute }),
      tunnel(4, { muted: true, mute: { ...MUTE, id: 41, scope: 'entity' } }),
      // Muted but without its mute (an older server): neither muted again nor unmuted.
      tunnel(5, { muted: true, mute: null }),
    ];
    const actions = selectionActions(rows);
    expect(actions.toMute.map((e) => e.name)).toEqual(['Branch-1 - Partner VPN']);
    expect(actions.toUnmute.map((e) => e.entity_id)).toEqual(['vpn:peer>2', 'vpn:peer>3', 'vpn:peer>4']);
    expect(actions.muteIds).toEqual([40, 41]);
  });
});

describe('bulkLimitNote', () => {
  const ids = (n: number) => Array.from({ length: n }, (_, i) => i + 1);
  const rows = (n: number) => Array.from({ length: n }, (_, i) => tunnel(i));

  it('is null up to 500 of each', () => {
    expect(bulkLimitNote({ toMute: rows(500), muteIds: ids(500) })).toBeNull();
  });

  it('says how many are over the limit and how to narrow them', () => {
    expect(bulkLimitNote({ toMute: rows(501), muteIds: [] })).toBe(
      'Only 500 can be muted at once; 501 selected are not muted. Narrow the list with the filters or the search.',
    );
    expect(bulkLimitNote({ toMute: [], muteIds: ids(502) })).toBe(
      'Only 500 mutes can be removed at once; the selection is covered by 502. Narrow the list with the filters or the search.',
    );
  });
});

describe('outagesEmptyMessage', () => {
  it('says there were none when nothing is hidden', () => {
    expect(outagesEmptyMessage(7, true, 3)).toBe('No outages recorded in the last 7 days.');
    expect(outagesEmptyMessage(7, false, 0)).toBe('No outages recorded in the last 7 days.');
  });

  it('says what is muted is left out while it is', () => {
    expect(outagesEmptyMessage(30, false, 3)).toBe(
      'No outages in the last 30 days, leaving out the 3 muted: tick Show muted to list theirs.',
    );
    expect(outagesEmptyMessage(7, false, 1)).toContain('leaving out the 1 muted');
    expect(outagesEmptyMessage(7, false, undefined)).toBe(
      'No outages in the last 7 days, leaving out what is muted: tick Show muted to list theirs.',
    );
  });
});
