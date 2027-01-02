import { describe, expect, it, vi } from 'vitest';

import type { PathPick } from '@/pages/Topology/paths';

import { pathTraceSearch, pathUserSuggestionsQuery, reachabilityFileUrl, reachabilitySearch, topologyExportUrl, type MerakiSubnet } from './meraki';

const subnet: MerakiSubnet = {
  org_ref: 1,
  cidr: '10.1.10.0/24',
  name: 'VLAN 10 Data',
  kind: 'vlan',
  site_id: 'L_1',
  site_name: 'Branch 01',
  node_id: 'mx1',
  in_vpn: true,
};

const picks: PathPick[] = [
  { key: 'n:12', node: 12, label: 'core-sw1' },
  { key: 's:1:10.1.10.5:mx1', node: 'meraki:1:mx1', label: '10.1.10.5 · Branch 01', subnet, address: '10.1.10.5' },
];

function query(url: string): URLSearchParams {
  return new URLSearchParams(url.split('?')[1] ?? '');
}

describe('topologyExportUrl', () => {
  it('builds the plain export URL', () => {
    expect(topologyExportUrl(null)).toBe('/api/topology/export.html');
    expect(topologyExportUrl(7, true)).toBe('/api/topology/export.html?group_id=7&download=1');
  });

  it('leaves out the path tracer only when asked', () => {
    expect(query(topologyExportUrl(null, true, null, false)).get('engine')).toBe('0');
    expect(query(topologyExportUrl(null, true, null)).get('engine')).toBeNull();
  });

  it('carries the open path and its traffic', () => {
    const url = topologyExportUrl(7, false, { picks, traffic: { protocol: 'tcp', port: 443 } });
    const params = query(url);
    expect(params.get('group_id')).toBe('7');
    expect(params.get('download')).toBeNull();
    expect(JSON.parse(params.get('path') ?? '')).toEqual({
      traffic: { protocol: 'tcp', port: 443 },
      picks: [
        { key: 'n:12', node: 12, label: 'core-sw1' },
        { key: 's:1:10.1.10.5:mx1', node: 'meraki:1:mx1', label: '10.1.10.5 · Branch 01', subnet, address: '10.1.10.5' },
      ],
    });
  });

  it('keeps a typed address with no subnet or map owner in the exported path', () => {
    const outside = { key: 'i:203.0.113.9', address: '203.0.113.9', label: '203.0.113.9' };
    const app = { key: 'app:example.com', app: 'example.com', label: 'example.com' };
    const url = topologyExportUrl(null, true, { picks: [picks[1], outside, app], traffic: { protocol: 'tcp', port: 443 } });
    expect(JSON.parse(query(url).get('path') ?? '').picks).toEqual([picks[1], outside]);
  });

  it('carries the user the flow is from only when one is named', () => {
    const asked = topologyExportUrl(null, false, { picks, traffic: { protocol: '' }, sourceUser: ' alice@example.com ' });
    expect(JSON.parse(query(asked).get('path') ?? '')).toMatchObject({ source_user: 'alice@example.com' });
    for (const sourceUser of [undefined, '', '   ']) {
      const plain = topologyExportUrl(null, false, { picks, traffic: { protocol: '' }, sourceUser });
      expect(JSON.parse(query(plain).get('path') ?? '')).not.toHaveProperty('source_user');
    }
  });

  it('leaves the path out without picks', () => {
    expect(query(topologyExportUrl(null, true, { picks: [], traffic: { protocol: '' } })).has('path')).toBe(false);
    expect(query(topologyExportUrl(null, true, null)).has('path')).toBe(false);
  });
});

describe('pathTraceSearch', () => {
  it('sends the user the flow is from only when one is named', () => {
    const ends = { source: '192.0.2.10', destination: '198.51.100.20', protocol: 'tcp', port: 443 };
    const asked = new URLSearchParams(pathTraceSearch({ ...ends, source_user: ' example\\alice ' }));
    expect(asked.get('source_user')).toBe('example\\alice');
    expect(asked.get('port')).toBe('443');
    expect(new URLSearchParams(pathTraceSearch(ends)).has('source_user')).toBe(false);
    expect(new URLSearchParams(pathTraceSearch({ ...ends, source_user: '  ' })).has('source_user')).toBe(false);
  });
});

describe('reachabilitySearch', () => {
  it('keeps only the filters that are set', () => {
    const search = reachabilitySearch({
      destination: '10.0.10.20',
      protocol: 'tcp',
      port: 445,
      vlans: ' 100, 110-120 ',
      name: '',
      exclude: 'voice,guest',
      in_vpn: undefined,
    });
    const params = new URLSearchParams(search);
    expect([...params.keys()]).toEqual(['destination', 'protocol', 'port', 'vlans', 'exclude']);
    expect(params.get('vlans')).toBe('100, 110-120');
    expect(params.get('exclude')).toBe('voice,guest');
  });

  it('builds the file download URL with the same filters', () => {
    const sweep = { destination: '10.0.10.20', protocol: '', name: '/^VLAN 1\\d\\d /' };
    const url = reachabilityFileUrl(sweep);
    expect(url.startsWith('/api/topology/reachability?')).toBe(true);
    const params = query(url);
    expect(params.get('format')).toBe('xlsx');
    expect(params.get('name')).toBe('/^VLAN 1\\d\\d /');
    expect(params.has('protocol')).toBe(false);
    expect(params.has('verdict')).toBe(false);

    const shown = query(reachabilityFileUrl(sweep, 'csv', 'blocked'));
    expect(shown.get('format')).toBe('csv');
    expect(shown.get('verdict')).toBe('blocked');
    expect(query(reachabilityFileUrl(sweep, 'xlsx', null)).has('verdict')).toBe(false);
  });

  it('sends the user the sweep is traced as only when one is named, in the downloads too', () => {
    const sweep = { destination: '10.0.10.20', protocol: 'tcp', port: 445 };
    const asked = { ...sweep, source_user: ' alice@example.com ' };
    expect(new URLSearchParams(reachabilitySearch(asked)).get('source_user')).toBe('alice@example.com');
    expect(query(reachabilityFileUrl(asked, 'csv')).get('source_user')).toBe('alice@example.com');
    for (const source_user of [undefined, '', '   ']) {
      expect(new URLSearchParams(reachabilitySearch({ ...sweep, source_user })).has('source_user')).toBe(false);
      expect(query(reachabilityFileUrl({ ...sweep, source_user }, 'csv')).has('source_user')).toBe(false);
    }
  });
});

describe('pathUserSuggestionsQuery', () => {
  it('asks for the users holding the text, from two characters on', async () => {
    expect(pathUserSuggestionsQuery('l').enabled).toBe(false);
    const lookup = pathUserSuggestionsQuery(' lee park ');
    expect(lookup.enabled).toBe(true);
    const fetched = vi.fn(async () => new Response('{"items":[]}', { headers: { 'content-type': 'application/json' } }));
    vi.stubGlobal('fetch', fetched);
    try {
      await (lookup.queryFn as (context: { signal?: AbortSignal }) => Promise<unknown>)({});
      expect(String((fetched.mock.calls[0] as unknown[])[0])).toBe('/api/topology/path/users?q=lee%20park&limit=8');
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
