import { describe, expect, it } from 'vitest';

import type { TopologyProblem } from '@/api/dashboard';
import type { TopologySource } from '@/api/meraki';

import {
  STALE_FALLBACK_MS,
  bulkMuteRequestBody,
  bulkUnmuteConfirmMessage,
  classifySourceHealth,
  describeProblem,
  isSourceStale,
  isTrackedSource,
  matchesAvailabilityState,
  muteBadgeTitle,
  muteEntityChoiceLabel,
  muteTargetsLabel,
  parseAvailabilityState,
  problemLocation,
  sourceLabel,
  staleAfterMs,
  summarizeSources,
  unmuteConfirmMessage,
} from './sourceHealth';

const NOW = Date.parse('2026-03-10T12:00:00Z');
const HOUR = 60 * 60 * 1000;

function iso(msBeforeNow: number): string {
  return new Date(NOW - msBeforeNow).toISOString();
}

function source(over: Partial<TopologySource> = {}): TopologySource {
  return {
    key: 'org:1',
    type: 'meraki',
    id: 1,
    name: 'Example Org',
    status: 'success',
    last_collected_at: iso(HOUR / 2),
    message: '',
    detail: '',
    warning_count: 0,
    collecting: false,
    can_collect: true,
    enabled: true,
    demo: false,
    ...over,
  };
}

function problem(over: Partial<TopologyProblem> = {}): TopologyProblem {
  return {
    provider: 'cato',
    provider_label: 'Cato',
    org_ref: 11,
    org_name: 'Example account',
    entity_type: 'tunnel',
    type_label: 'Tunnel',
    entity_id: 't1',
    name: 'Tunnel 1',
    site: 'Branch A',
    host_id: null,
    state: 'down',
    raw_status: 'down',
    since: '2026-03-10 11:00:00',
    ...over,
  };
}

describe('isTrackedSource', () => {
  it('skips disabled and demo sources', () => {
    expect(isTrackedSource(source())).toBe(true);
    expect(isTrackedSource(source({ enabled: false }))).toBe(false);
    expect(isTrackedSource(source({ demo: true }))).toBe(false);
  });
});

describe('staleAfterMs', () => {
  it('is twice the scheduled interval, read from the last and next collection', () => {
    const s = source({ last_collected_at: iso(HOUR), next_collection_at: iso(-HOUR) });
    expect(staleAfterMs(s)).toBe(4 * HOUR);
  });
  it('reads a backend stamp without a zone as UTC', () => {
    const s = source({ last_collected_at: '2026-03-10 10:00:00', next_collection_at: '2026-03-10T13:00:00+00:00' });
    expect(staleAfterMs(s)).toBe(6 * HOUR);
  });
  it('falls back to the constant without a schedule', () => {
    expect(staleAfterMs(source({ type: 'aws' }))).toBe(STALE_FALLBACK_MS);
    expect(staleAfterMs(source({ next_collection_at: null }))).toBe(STALE_FALLBACK_MS);
    // A next collection that is not after the last one says nothing about the interval.
    expect(staleAfterMs(source({ last_collected_at: iso(HOUR), next_collection_at: iso(HOUR) }))).toBe(
      STALE_FALLBACK_MS,
    );
  });
  it('never applies to a source opted out of scheduled collection', () => {
    expect(staleAfterMs(source({ auto_collect: false }))).toBeNull();
  });
});

describe('isSourceStale', () => {
  it('compares the age of the last collection with the threshold', () => {
    const scheduled = { next_collection_at: iso(-HOUR / 2) }; // hourly: last 30 min ago, next in 30 min
    expect(isSourceStale(source({ last_collected_at: iso(HOUR / 2), ...scheduled }), NOW)).toBe(false);
    // Overdue: collected 3h ago on an hourly schedule (next was due 2h ago).
    expect(isSourceStale(source({ last_collected_at: iso(3 * HOUR), next_collection_at: iso(2 * HOUR) }), NOW)).toBe(
      true,
    );
    expect(isSourceStale(source({ type: 'azure', last_collected_at: iso(23 * HOUR) }), NOW)).toBe(false);
    expect(isSourceStale(source({ type: 'azure', last_collected_at: iso(25 * HOUR) }), NOW)).toBe(true);
    expect(isSourceStale(source({ auto_collect: false, last_collected_at: iso(100 * HOUR) }), NOW)).toBe(false);
  });
  it('is never stale without a collection', () => {
    expect(isSourceStale(source({ last_collected_at: null }), NOW)).toBe(false);
  });
});

describe('classifySourceHealth', () => {
  it('picks the worst verdict that applies', () => {
    const old = iso(48 * HOUR);
    expect(classifySourceHealth(source({ status: 'failed', last_collected_at: old, warning_count: 3 }), NOW)).toBe(
      'failed',
    );
    expect(classifySourceHealth(source({ status: 'partial', last_collected_at: old, warning_count: 3 }), NOW)).toBe(
      'partial',
    );
    expect(classifySourceHealth(source({ last_collected_at: old, warning_count: 3 }), NOW)).toBe('stale');
    expect(classifySourceHealth(source({ warning_count: 3 }), NOW)).toBe('warnings');
    expect(classifySourceHealth(source(), NOW)).toBe('healthy');
  });
  it('has nothing to judge before the first collection', () => {
    expect(classifySourceHealth(source({ status: 'never', last_collected_at: null }), NOW)).toBe('never');
    // A first collection that failed is still a failure.
    expect(classifySourceHealth(source({ status: 'failed', last_collected_at: null }), NOW)).toBe('failed');
  });
});

describe('summarizeSources', () => {
  it('buckets tracked sources and leaves out disabled, demo and never-collected ones', () => {
    const failed = source({ key: 'a', status: 'failed' });
    const partial = source({ key: 'b', status: 'partial' });
    const stale = source({ key: 'c', type: 'gcp', last_collected_at: iso(30 * HOUR) });
    const warned = source({ key: 'd', warning_count: 2 });
    const summary = summarizeSources(
      [
        failed,
        partial,
        stale,
        warned,
        source({ key: 'e' }),
        source({ key: 'f', status: 'failed', enabled: false }),
        source({ key: 'g', status: 'failed', demo: true }),
        source({ key: 'h', status: 'never', last_collected_at: null }),
      ],
      NOW,
    );
    expect(summary.total).toBe(5);
    expect(summary.healthy).toBe(1);
    expect(summary.failed).toEqual([failed]);
    expect(summary.partial).toEqual([partial]);
    expect(summary.stale).toEqual([stale]);
    expect(summary.warnings).toEqual([warned]);
  });
  it('is empty for no sources', () => {
    expect(summarizeSources([], NOW)).toEqual({ total: 0, healthy: 0, failed: [], partial: [], stale: [], warnings: [] });
  });
});

describe('availability state filter', () => {
  it("'muted' matches only muted entities", () => {
    expect(matchesAvailabilityState({ current_state: 'down', muted: true }, 'muted')).toBe(true);
    expect(matchesAvailabilityState({ current_state: 'up', muted: true }, 'muted')).toBe(true);
    expect(matchesAvailabilityState({ current_state: 'down', muted: false }, 'muted')).toBe(false);
    // An older server sends no flag: nothing is muted.
    expect(matchesAvailabilityState({ current_state: 'down' }, 'muted')).toBe(false);
  });
  it("'problem' leaves a muted down entity out", () => {
    expect(matchesAvailabilityState({ current_state: 'down', muted: true }, 'problem')).toBe(false);
    expect(matchesAvailabilityState({ current_state: 'degraded', muted: true }, 'degraded')).toBe(false);
    expect(matchesAvailabilityState({ current_state: 'down', muted: true }, 'down')).toBe(false);
    expect(matchesAvailabilityState({ current_state: 'down', muted: false }, 'problem')).toBe(true);
    // Up and unknown match by state, muted or not.
    expect(matchesAvailabilityState({ current_state: 'up', muted: true }, 'up')).toBe(true);
    expect(matchesAvailabilityState({ current_state: 'unknown', muted: true }, 'unknown')).toBe(true);
  });
  it("parses 'muted' from the query string", () => {
    expect(parseAvailabilityState('muted')).toBe('muted');
  });
});

describe('mute wording', () => {
  it('names the entity type of the single-entity choice', () => {
    expect(muteEntityChoiceLabel('device')).toBe('This device only');
    expect(muteEntityChoiceLabel('uplink')).toBe('This uplink only');
    expect(muteEntityChoiceLabel('vpn_connection')).toBe('This VPN connection only');
    expect(muteEntityChoiceLabel('service')).toBe('This service only');
    expect(muteEntityChoiceLabel('certificate')).toBe('This certificate only');
  });
  it('says a site unmute covers the whole site', () => {
    expect(unmuteConfirmMessage('Branch-12 MX', { scope: 'entity' }, 'Branch-12')).toBe('Unmute Branch-12 MX?');
    expect(unmuteConfirmMessage('Branch-12 MX', { scope: 'site' }, 'Branch-12')).toBe(
      'Unmute Branch-12 MX?\nThis unmutes everything at site Branch-12.',
    );
    // A tunnel stored under the hub's site, muted through the branch site.
    expect(unmuteConfirmMessage('Hub - Branch-12', { scope: 'site', site: 'Branch-12' }, 'Hub')).toBe(
      'Unmute Hub - Branch-12?\nThis unmutes everything at site Branch-12.',
    );
  });
  it('says the mute of the device covers more than the entity', () => {
    const through = { scope: 'entity' as const, through_device: true, device_name: 'Branch-12 MX' };
    expect(unmuteConfirmMessage('Branch-12 wan1', through, 'Branch-12')).toBe(
      'Unmute Branch-12 wan1?\nIt is muted by the mute of device Branch-12 MX. ' +
        'This unmutes that device and everything else its mute covers.',
    );
    // A device the account may not see is not named.
    expect(unmuteConfirmMessage('Branch-12 wan1', { ...through, device_name: '' }, 'Branch-12')).toBe(
      'Unmute Branch-12 wan1?\nIt is muted by the mute of its device. ' +
        'This unmutes that device and everything else its mute covers.',
    );
    // The entity's own mute says nothing more.
    expect(unmuteConfirmMessage('Branch-12 wan1', { scope: 'entity', through_device: false }, 'Branch-12')).toBe(
      'Unmute Branch-12 wan1?',
    );
  });
  it('titles the Muted badge with reason, who and when', () => {
    const title = muteBadgeTitle({ reason: 'Not installed yet', created_by: 'alice', created_at: '2026-11-13 10:00:00' });
    expect(title.startsWith('Not installed yet - alice, ')).toBe(true);
    expect(title).toContain('2026');
  });
});

describe('bulk mute wording', () => {
  const tunnel = (n: number) => ({ entity_type: 'tunnel', name: `Branch-${n} - Partner VPN`, site: `Branch-${n}` });

  it('counts the targets by their type, or as integration items when the types differ', () => {
    expect(muteTargetsLabel([tunnel(1), tunnel(2)])).toBe('2 tunnels');
    expect(muteTargetsLabel([tunnel(1)])).toBe('1 tunnel');
    expect(muteTargetsLabel([{ entity_type: 'vpn_connection' }, { entity_type: 'vpn_connection' }])).toBe(
      '2 VPN connections',
    );
    expect(muteTargetsLabel([tunnel(1), { entity_type: 'device' }])).toBe('2 integration items');
    expect(muteTargetsLabel([{ entity_type: 'gadget' }, { entity_type: 'gadget' }])).toBe('2 integration items');
  });

  it('builds one bulk body with the trimmed reason and each entity, without names or sites', () => {
    const t = { provider: 'meraki', org_ref: 7, entity_type: 'tunnel', entity_id: 'vpn:a>b', name: 'Branch-1 - Partner VPN', site: 'Branch-1' };
    expect(bulkMuteRequestBody([t, { ...t, org_ref: 8, entity_id: 'vpn:c>d' }], '  Peer not configured  ')).toEqual({
      reason: 'Peer not configured',
      entities: [
        { provider: 'meraki', org_ref: 7, entity_type: 'tunnel', entity_id: 'vpn:a>b' },
        { provider: 'meraki', org_ref: 8, entity_type: 'tunnel', entity_id: 'vpn:c>d' },
      ],
    });
  });

  it('asks to unmute how many, and names the sites a site mute covers', () => {
    const entityMute = { scope: 'entity' as const };
    expect(bulkUnmuteConfirmMessage([1, 2, 3].map((n) => ({ ...tunnel(n), mute: entityMute })))).toBe(
      'Unmute 3 tunnels?',
    );
    // One row: the single-entity wording.
    expect(bulkUnmuteConfirmMessage([{ ...tunnel(1), mute: { scope: 'site' } }])).toBe(
      'Unmute Branch-1 - Partner VPN?\nThis unmutes everything at site Branch-1.',
    );
    // Two rows under one site mute name the site once; the mute's own site wins over the row's.
    const site12 = { scope: 'site' as const, site: 'Branch-12' };
    expect(
      bulkUnmuteConfirmMessage([
        { ...tunnel(1), mute: site12 },
        { ...tunnel(2), mute: site12 },
        { ...tunnel(3), mute: entityMute },
      ]),
    ).toBe('Unmute 3 tunnels?\nThis unmutes everything at site Branch-12, not only what is selected.');
    // Rows muted by their device's mute name the devices, after the sites.
    const via = (device_name: string) => ({ scope: 'entity' as const, through_device: true, device_name });
    expect(
      bulkUnmuteConfirmMessage([
        { ...tunnel(1), mute: via('Branch-1 MX') },
        { ...tunnel(2), mute: via('Branch-1 MX') },
        { ...tunnel(3), mute: entityMute },
      ]),
    ).toBe('Unmute 3 tunnels?\nThis unmutes device Branch-1 MX and everything its mute covers, not only what is selected.');
    expect(
      bulkUnmuteConfirmMessage([
        { ...tunnel(1), mute: via('Branch-1 MX') },
        { ...tunnel(2), mute: via('Branch-2 MX') },
        { ...tunnel(3), mute: site12 },
      ]),
    ).toBe(
      'Unmute 3 tunnels?\nThis unmutes everything at site Branch-12, not only what is selected.\n' +
        'This unmutes devices Branch-1 MX and Branch-2 MX and everything their mutes cover, not only what is selected.',
    );
    expect(
      bulkUnmuteConfirmMessage([
        { ...tunnel(1), mute: via('Branch-1 MX') },
        { ...tunnel(2), mute: via('') },
      ]),
    ).toBe(
      'Unmute 2 tunnels?\nThis unmutes the devices whose mutes cover them, and everything else those mutes cover, ' +
        'not only what is selected.',
    );
    const many = Array.from({ length: 12 }, (_, i) => ({ ...tunnel(i + 1), mute: { scope: 'site' as const } }));
    expect(bulkUnmuteConfirmMessage(many)).toBe(
      'Unmute 12 tunnels?\nThis unmutes everything at sites Branch-1, Branch-2, Branch-3, Branch-4, Branch-5, ' +
        'Branch-6, Branch-7, Branch-8, Branch-9, Branch-10 and 2 more, not only what is selected.',
    );
  });
});

describe('labels', () => {
  it('names a source by its type label', () => {
    expect(sourceLabel(source({ type: 'fmc', name: 'Lab FMC' }))).toBe('Cisco FMC: Lab FMC');
    expect(sourceLabel(source({ type: 'inventory', name: '' }))).toBe('Inventory');
  });
  it('describes a down entity with its site and organization', () => {
    expect(problemLocation(problem())).toBe('at Branch A (Example account)');
    expect(describeProblem(problem())).toBe('Cato Tunnel Tunnel 1 at Branch A (Example account)');
    // A site entity is its own site.
    const site = problem({ entity_type: 'site', type_label: 'Site', name: 'Branch A', org_name: '' });
    expect(describeProblem(site)).toBe('Cato Site Branch A');
  });
});
