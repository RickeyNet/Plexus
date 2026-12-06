import { afterEach, describe, expect, it, vi } from 'vitest';

import { groupLabel, type InventoryGroupFull, type InventoryHost } from '@/api/inventory';
import { SETTINGS_SERVICE_CREDENTIAL } from '@/lib/credentialChoice';

import {
  applyGroupOrder,
  COLLAPSED_KEY,
  componentsNote,
  describeSnmpWithheld,
  describeSshEnrichment,
  descendantIds,
  discoveryCredentialOptions,
  discoveredHostFacts,
  discoveredHostSshError,
  filterGroups,
  filterGroupsByCustomData,
  hiddenByCollapsedAncestor,
  hostMatchesQuery,
  hostSnmpProfileName,
  hostSnmpProfileToSend,
  isAwsInstanceId,
  loadCollapsedSet,
  moveIdBefore,
  snmpTestOutcome,
  snmpTestTargetError,
  sortGroups,
  sortHostsForQuery,
} from './helpers';

const host = (
  id: number,
  partial: Partial<InventoryHost> = {},
): InventoryHost => ({
  id,
  hostname: `h${id}`,
  ip_address: `10.0.0.${id}`,
  device_type: 'cisco_ios',
  ...partial,
});

const group = (
  id: number,
  name: string,
  hosts: InventoryHost[] = [],
  partial: Partial<InventoryGroupFull> = {},
): InventoryGroupFull => ({
  id,
  name,
  hosts,
  ...partial,
});

describe('hostMatchesQuery', () => {
  it('matches against hostname/ip/device_type case-insensitively', () => {
    const h = host(1, { hostname: 'core-sw1', ip_address: '10.0.0.5', device_type: 'cisco_nxos' });
    expect(hostMatchesQuery(h, 'CORE')).toBe(true);
    expect(hostMatchesQuery(h, '10.0.0.5')).toBe(true);
    expect(hostMatchesQuery(h, 'nxos')).toBe(true);
    expect(hostMatchesQuery(h, 'mismatch')).toBe(false);
  });

  it('returns false on empty query', () => {
    expect(hostMatchesQuery(host(1), '')).toBe(false);
  });

  it('matches against the AWS instance ID', () => {
    const h = host(1, { aws_instance_id: 'i-0123456789abcdef0' });
    expect(hostMatchesQuery(h, 'i-0123456789')).toBe(true);
    expect(hostMatchesQuery(host(2, { aws_instance_id: '' }), 'i-0')).toBe(false);
  });
});

describe('isAwsInstanceId', () => {
  it('accepts short and long instance IDs case-insensitively', () => {
    expect(isAwsInstanceId('i-0123abcd')).toBe(true);
    expect(isAwsInstanceId('i-0123456789abcdef0')).toBe(true);
    expect(isAwsInstanceId('I-0123456789ABCDEF0')).toBe(true);
    expect(isAwsInstanceId('i-0a99001')).toBe(true); // the demo account's
  });

  it('rejects anything else', () => {
    expect(isAwsInstanceId('')).toBe(false);
    expect(isAwsInstanceId('i-')).toBe(false);
    expect(isAwsInstanceId('i-0123456789abcdef01')).toBe(false); // 18 hex digits
    expect(isAwsInstanceId('i-0123456789abcdeg0')).toBe(false); // non-hex
    expect(isAwsInstanceId('vol-0123456789abcdef0')).toBe(false);
    expect(isAwsInstanceId(' i-0123456789abcdef0')).toBe(false); // untrimmed
  });
});

describe('filterGroups', () => {
  const groups = [
    group(1, 'Core', [host(1, { hostname: 'core-sw1' })], { description: 'Core switches' }),
    group(2, 'Edge', [host(2, { hostname: 'edge-rtr', device_type: 'cisco_ios' })]),
  ];

  it('returns all groups when query is blank', () => {
    expect(filterGroups(groups, '')).toHaveLength(2);
  });

  it('matches by group name', () => {
    expect(filterGroups(groups, 'core')).toHaveLength(1);
  });

  it('matches by group description', () => {
    expect(filterGroups(groups, 'switches')).toHaveLength(1);
  });

  it('matches by host hostname inside group', () => {
    expect(filterGroups(groups, 'edge-rtr')).toHaveLength(1);
  });
});

describe('sortGroups', () => {
  const groups = [
    group(1, 'Bravo', [host(1), host(2)]),
    group(2, 'Alpha', [host(3)]),
    group(3, 'Charlie', []),
  ];

  it('preserves order for "custom"', () => {
    expect(sortGroups(groups, 'custom').map((g) => g.id)).toEqual([1, 2, 3]);
  });

  it('sorts by name ascending and descending', () => {
    expect(sortGroups(groups, 'name_asc').map((g) => g.name)).toEqual([
      'Alpha',
      'Bravo',
      'Charlie',
    ]);
    expect(sortGroups(groups, 'name_desc').map((g) => g.name)).toEqual([
      'Charlie',
      'Bravo',
      'Alpha',
    ]);
  });

  it('sorts by host count', () => {
    expect(sortGroups(groups, 'hosts_desc').map((g) => g.id)).toEqual([1, 2, 3]);
    expect(sortGroups(groups, 'hosts_asc').map((g) => g.id)).toEqual([3, 2, 1]);
  });
});

describe('group hierarchy', () => {
  // Tree order as the API returns it: Meraki, its two sites, then Core.
  const tree = [
    group(1, 'Meraki', [], { parent_id: null, depth: 0, path: 'Meraki' }),
    group(2, 'Zulu', [host(1)], { parent_id: 1, depth: 1, path: 'Meraki / Zulu' }),
    group(3, 'Alpha', [host(2), host(3)], { parent_id: 1, depth: 1, path: 'Meraki / Alpha' }),
    group(4, 'Core', [host(4, { hostname: 'core-sw' })], { parent_id: null, depth: 0, path: 'Core' }),
    group(5, 'Deep', [], { parent_id: 3, depth: 2, path: 'Meraki / Alpha / Deep' }),
  ];

  it('sorts among siblings and keeps sub-groups under their parent', () => {
    expect(sortGroups(tree, 'name_asc').map((g) => g.id)).toEqual([4, 1, 3, 5, 2]);
    expect(sortGroups(tree, 'hosts_desc').map((g) => g.id)).toEqual([4, 1, 3, 5, 2]);
    expect(sortGroups(tree, 'custom').map((g) => g.id)).toEqual([1, 2, 3, 5, 4]);
  });

  it('applies a saved order among siblings', () => {
    expect(applyGroupOrder(tree, [4, 3, 1, 2]).map((g) => g.id)).toEqual([4, 1, 3, 5, 2]);
  });

  it('keeps the ancestors of a matching sub-group, and matches the path', () => {
    expect(filterGroups(tree, 'deep').map((g) => g.id)).toEqual([1, 3, 5]);
    expect(filterGroups(tree, 'meraki / zulu').map((g) => g.id)).toEqual([1, 2]);
    expect(filterGroups(tree, 'core-sw').map((g) => g.id)).toEqual([4]);
  });

  it('finds descendants and the groups a collapsed ancestor hides', () => {
    expect([...descendantIds(tree, 1)].sort()).toEqual([2, 3, 5]);
    expect([...descendantIds(tree, 5)]).toEqual([]);
    expect([...hiddenByCollapsedAncestor(tree, new Set([3]))]).toEqual([5]);
    expect([...hiddenByCollapsedAncestor(tree, new Set([1]))].sort()).toEqual([2, 3, 5]);
  });

  it('labels a group by its path, or its name without one', () => {
    expect(groupLabel(tree[4])).toBe('Meraki / Alpha / Deep');
    expect(groupLabel({ name: 'Flat' })).toBe('Flat');
  });
});

describe('sortHostsForQuery', () => {
  it('bubbles matching hosts to the top, leaves order alone otherwise', () => {
    const hosts = [host(1, { hostname: 'no-match' }), host(2, { hostname: 'core-x' })];
    expect(sortHostsForQuery(hosts, 'core').map((h) => h.id)).toEqual([2, 1]);
    expect(sortHostsForQuery(hosts, '').map((h) => h.id)).toEqual([1, 2]);
  });
});

describe('discovery SSH show version', () => {
  const base = {
    enabled: true,
    credential: 'plexus-svc',
    credential_source: 'service' as const,
    skipped_reason: '',
  };

  it('describes the enrichment run', () => {
    expect(describeSshEnrichment(null)).toBe('');
    expect(describeSshEnrichment({ ...base, enabled: false, credential: null, credential_source: null })).toBe(
      'SSH show version: off.',
    );
    expect(
      describeSshEnrichment({ ...base, credential: null, credential_source: null, skipped_reason: 'No Plexus service credential is set' }),
    ).toBe('SSH show version skipped: No Plexus service credential is set.');
    expect(describeSshEnrichment({ ...base, attempted: 13, enriched: 11, failed: 2 })).toBe(
      'SSH show version (plexus-svc, service credential): read 11 of 13 hosts, 2 failed.',
    );
    expect(
      describeSshEnrichment({ ...base, credential: 'mine', credential_source: 'explicit', attempted: 1, enriched: 1, failed: 0 }),
    ).toBe('SSH show version (mine): read 1 of 1 host.');
    expect(describeSshEnrichment({ ...base, attempted: 0 })).toBe(
      'SSH show version (plexus-svc, service credential): no host answered on SSH.',
    );
    expect(
      describeSshEnrichment({ ...base, credential: 'ups-login', credential_source: 'group', attempted: 2, enriched: 2, failed: 0 }),
    ).toBe('SSH show version (ups-login, remembered for this group): read 2 of 2 hosts.');
    expect(
      describeSshEnrichment({ ...base, attempted: 1, enriched: 1, failed: 0, note: 'The credential this group remembers cannot be used' }),
    ).toBe(
      'SSH show version (plexus-svc, service credential): read 1 of 1 host. The credential this group remembers cannot be used.',
    );
  });

  it('describes the targets probed without SNMP', () => {
    expect(describeSnmpWithheld(undefined)).toBe('');
    expect(describeSnmpWithheld({ count: 0, reason: '' })).toBe('');
    expect(describeSnmpWithheld({ count: 1, reason: 'Only confirmed hosts.' })).toBe(
      'SNMP: 1 address probed without SNMP. Only confirmed hosts.',
    );
    expect(describeSnmpWithheld({ count: 3, reason: 'Only confirmed hosts.' })).toBe(
      'SNMP: 3 addresses probed without SNMP. Only confirmed hosts.',
    );
  });

  it('sends the remembered credential choice of a scan or sync', () => {
    // The group's credential preselected: sent (the server keeps it).
    expect(discoveryCredentialOptions('12', false, 12)).toEqual({ credentialId: 12, useServiceCredential: false });
    // The group's credential is not in the user's list and the default
    // was left alone: nothing, the server decides and says why.
    expect(discoveryCredentialOptions(SETTINGS_SERVICE_CREDENTIAL, false, 7)).toEqual({
      credentialId: null,
      useServiceCredential: false,
    });
    expect(discoveryCredentialOptions('4', false, 7)).toEqual({ credentialId: null, useServiceCredential: false });
    // A pick is sent; the Settings placeholder tells the group to forget.
    expect(discoveryCredentialOptions(SETTINGS_SERVICE_CREDENTIAL, true, 7)).toEqual({
      credentialId: null,
      useServiceCredential: true,
    });
    expect(discoveryCredentialOptions('4', true, 7)).toEqual({ credentialId: 4, useServiceCredential: false });
    // No remembered credential: the default as before.
    expect(discoveryCredentialOptions('4', false, null)).toEqual({ credentialId: 4, useServiceCredential: false });
    expect(discoveryCredentialOptions(SETTINGS_SERVICE_CREDENTIAL, false, null)).toEqual({
      credentialId: null,
      useServiceCredential: true,
    });
  });

  it('lists what a host reported and its SSH error', () => {
    const host = {
      ip_address: '10.0.0.1',
      model: 'C9300-48P',
      software_version: '17.09.04a',
      serial_number: 'FOC2345X0AB',
      discovery: { ssh: { ok: true } },
    };
    expect(discoveredHostFacts(host)).toBe('C9300-48P · 17.09.04a · S/N FOC2345X0AB');
    expect(discoveredHostSshError(host)).toBe('');
    const failed = { ip_address: '10.0.0.2', discovery: { ssh: { ok: false, error: 'Authentication failed.' } } };
    expect(discoveredHostFacts(failed)).toBe('');
    expect(discoveredHostSshError(failed)).toBe('Authentication failed.');
    expect(discoveredHostSshError({ ip_address: '10.0.0.3' })).toBe('');
  });
});

describe('filterGroupsByCustomData', () => {
  const core = { id: 1, name: 'core', color: 'blue' };
  const edge = { id: 2, name: 'edge', color: 'green' };
  const tree = [
    group(1, 'Campus', [host(1, { ip_address: '192.0.2.1' })], { parent_id: null }),
    group(
      2,
      'Building A',
      [
        host(2, { ip_address: '192.0.2.2', tags: [core] }),
        host(3, { ip_address: '192.0.2.3', custom_fields: { env: 'prod' } }),
      ],
      { parent_id: 1 },
    ),
    group(3, 'Lab', [host(4, { ip_address: '198.51.100.4' }), host(5, { ip_address: '198.51.100.5' })], {
      parent_id: null,
      tags: [core],
      custom_fields: { env: 'lab' },
    }),
    group(4, 'Edge', [host(6, { ip_address: '203.0.113.6', tags: [edge] })], { parent_id: null }),
  ];
  const ids = (groups: InventoryGroupFull[]) =>
    groups.map((g) => [g.id, (g.hosts ?? []).map((h) => h.id)]);

  it('keeps every host of a group that matches by its own tags or fields', () => {
    expect(ids(filterGroupsByCustomData(tree, { tagIds: [], fields: { env: 'lab' } }))).toEqual([[3, [4, 5]]]);
  });

  it('keeps only the matching hosts of a group that matches through its hosts', () => {
    expect(ids(filterGroupsByCustomData(tree, { tagIds: [1], fields: {} }))).toEqual([
      [1, []],
      [2, [2]],
      [3, [4, 5]],
    ]);
    expect(ids(filterGroupsByCustomData(tree, { tagIds: [], fields: { env: '*' } }))).toEqual([
      [1, []],
      [2, [3]],
      [3, [4, 5]],
    ]);
  });

  it('drops a group with no match of either kind', () => {
    expect(ids(filterGroupsByCustomData(tree, { tagIds: [2], fields: {} }))).toEqual([[4, [6]]]);
    expect(filterGroupsByCustomData(tree, { tagIds: [1, 2], fields: {} })).toEqual([]);
  });

  it('returns the input unchanged for an empty filter', () => {
    expect(filterGroupsByCustomData(tree, { tagIds: [], fields: {} })).toBe(tree);
    expect(filterGroupsByCustomData(tree, { tagIds: [], fields: {}, device: { role: [] } })).toBe(tree);
  });
});

describe('filterGroupsByCustomData with device model facets', () => {
  const core = { id: 1, name: 'core', color: 'blue' };
  const tree = [
    group(1, 'Campus', [
      host(1, { ip_address: '192.0.2.1', role_id: 10, site_id: 3 }),
      host(2, { ip_address: '192.0.2.2', role_id: 11, tags: [core] }),
      host(3, { ip_address: '192.0.2.3' }),
    ]),
    group(2, 'Lab', [host(4, { ip_address: '198.51.100.4', role_id: 10 }), host(5, { ip_address: '198.51.100.5' })], {
      tags: [core],
    }),
  ];
  const ids = (groups: InventoryGroupFull[]) => groups.map((g) => [g.id, (g.hosts ?? []).map((h) => h.id)]);

  it('keeps only hosts that match the facets, and groups that have one', () => {
    expect(ids(filterGroupsByCustomData(tree, { tagIds: [], fields: {}, device: { role: [11] } }))).toEqual([[1, [2]]]);
    expect(ids(filterGroupsByCustomData(tree, { tagIds: [], fields: {}, device: { role: [10, 'none'] } }))).toEqual([
      [1, [1, 3]],
      [2, [4, 5]],
    ]);
  });

  it('applies the facets to the hosts of a group that matches by its own tags', () => {
    expect(ids(filterGroupsByCustomData(tree, { tagIds: [1], fields: {}, device: { role: [10] } }))).toEqual([[2, [4]]]);
  });

  it('needs the tags and the facets on a host of a group that does not match itself', () => {
    expect(ids(filterGroupsByCustomData(tree, { tagIds: [1], fields: {}, device: { role: [11] } }))).toEqual([[1, [2]]]);
    expect(filterGroupsByCustomData(tree, { tagIds: [1], fields: {}, device: { site: [3] } })).toEqual([]);
  });
});

describe('hostSnmpProfileToSend', () => {
  it('sends an edit only when the choice changed', () => {
    expect(hostSnmpProfileToSend('p1', 'p1', true)).toBeUndefined();
    expect(hostSnmpProfileToSend(undefined, '', true)).toBeUndefined();
    expect(hostSnmpProfileToSend('', 'p2', true)).toBe('p2');
    // Back to the group's profile clears it.
    expect(hostSnmpProfileToSend('p1', '', true)).toBe('');
  });

  it('sends a create only when a profile was chosen', () => {
    expect(hostSnmpProfileToSend(undefined, '', false)).toBeUndefined();
    expect(hostSnmpProfileToSend(undefined, 'p2', false)).toBe('p2');
  });
});

describe('hostSnmpProfileName', () => {
  const profiles = [{ id: 'p1', name: 'core-v3' }];

  it('names the host profile', () => {
    expect(hostSnmpProfileName({ snmp_profile_id: 'p1' }, profiles)).toBe('core-v3');
  });

  it('is null on the group profile or a deleted one', () => {
    expect(hostSnmpProfileName({}, profiles)).toBeNull();
    expect(hostSnmpProfileName({ snmp_profile_id: '' }, profiles)).toBeNull();
    expect(hostSnmpProfileName({ snmp_profile_id: 'gone' }, profiles)).toBeNull();
  });
});

describe('snmpTestOutcome', () => {
  it('keeps the device read on success', () => {
    const result = { hostname: 'edge-a', ip_address: '192.0.2.10' };
    expect(snmpTestOutcome({ success: true, result })).toEqual({ ok: true, data: result });
  });

  it('keeps the error on failure', () => {
    expect(snmpTestOutcome({ success: false, error: 'timeout' })).toEqual({ ok: false, error: 'timeout' });
    expect(snmpTestOutcome({ success: false })).toEqual({ ok: false, error: 'Unknown error' });
  });
});

describe('componentsNote', () => {
  it('counts the hardware components a serial fetch stored, nothing at zero', () => {
    expect(componentsNote(0)).toBe('');
    expect(componentsNote(1)).toBe(' Stored 1 hardware component.');
    expect(componentsNote(12)).toBe(' Stored 12 hardware components.');
  });
});

describe('moveIdBefore', () => {
  it('puts the dragged id just before the target', () => {
    expect(moveIdBefore([1, 2, 3, 4], 4, 2)).toEqual([1, 4, 2, 3]);
    expect(moveIdBefore([1, 2, 3, 4], 1, 4)).toEqual([2, 3, 1, 4]);
  });

  it('adds a dragged id the saved order does not know yet', () => {
    expect(moveIdBefore([1, 2], 9, 2)).toEqual([1, 9, 2]);
  });

  it('changes nothing when the target is not in the order', () => {
    expect(moveIdBefore([1, 2, 3], 3, 7)).toBeNull();
  });
});

describe('loadCollapsedSet', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const stored = (value: string | null) =>
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => (key === COLLAPSED_KEY ? value : null),
    });

  it('reads the saved group ids', () => {
    stored('[3, "5"]');
    expect([...loadCollapsedSet()]).toEqual([3, 5]);
  });

  it('drops entries that are not numbers', () => {
    stored('[1, "abc", {"id": 2}, 4]');
    expect([...loadCollapsedSet()]).toEqual([1, 4]);
  });

  it('is empty for a value that is not a list', () => {
    stored('{"1": true}');
    expect(loadCollapsedSet().size).toBe(0);
    stored('not json');
    expect(loadCollapsedSet().size).toBe(0);
    stored(null);
    expect(loadCollapsedSet().size).toBe(0);
  });
});

describe('snmpTestTargetError', () => {
  it('accepts a single IPv4 address', () => {
    expect(snmpTestTargetError('192.0.2.10')).toBeNull();
    expect(snmpTestTargetError(' 203.0.113.255 ')).toBeNull();
  });

  it('refuses octets above 255', () => {
    expect(snmpTestTargetError('999.999.999.999')).toMatch(/IPv4 address/);
    expect(snmpTestTargetError('192.0.2.256')).toMatch(/IPv4 address/);
  });

  it('refuses a network, an IPv6 address and text', () => {
    expect(snmpTestTargetError('192.0.2.0/24')).toMatch(/single IPv4/);
    expect(snmpTestTargetError('2001:db8::1')).toMatch(/single IPv4/);
    expect(snmpTestTargetError('router.example.com')).toMatch(/single IPv4/);
  });

  it('asks for an address when empty', () => {
    expect(snmpTestTargetError('  ')).toMatch(/required/);
  });
});
