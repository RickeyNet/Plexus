import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { PathTrace as PathTraceResult } from '@/api/meraki';

import { OffMapLegNote, PathTrace, PortOffers } from './PathTracePanel';
import { appPick, parseTraffic } from './paths';

const state = vi.hoisted(() => ({ result: undefined as unknown }));

vi.mock('@/api/meraki', async (original) => ({
  ...(await original<typeof import('@/api/meraki')>()),
  usePathTrace: (query: unknown) => ({ isPending: !query || !state.result, data: query ? state.result : undefined, error: null }),
}));

const NAME = 'files.example.com';
const OUT = 'out to the internet';

function answer(extra: Partial<PathTraceResult>): PathTraceResult {
  const direction = { verdict: 'unknown', summary: 'Not traced.', hops: [], ports: null };
  return {
    applies: true,
    traffic: 'any traffic',
    verdict: 'unknown',
    summary: '',
    asymmetric: { status: 'unknown', text: '' },
    request: direction,
    reply: direction,
    ports: null,
    notes: [],
    ...extra,
  } as PathTraceResult;
}

/** The leg as Path Mode draws it: the off-map note and the trace. */
function show(result: PathTraceResult | undefined) {
  state.result = result;
  const query = { source: '192.0.2.10', destination_app: NAME, protocol: '' };
  return renderToStaticMarkup(
    <>
      <OffMapLegNote app query={query} />
      <PathTrace forward={query} backward={null} />
    </>,
  );
}

describe('a typed name on the Path Mode page', () => {
  it('is picked under its own name', () => {
    expect(appPick(NAME).label).toBe(NAME);
  });

  it('is not said to go to the internet while it is being traced', () => {
    expect(show(undefined)).not.toContain(OUT);
  });

  const hop = { node: 1, label: 'edge-a', site: '', in: null, out: null, status: 'ok', items: [] };

  it.each([
    ['with hops', 'Every hop allows it.', [hop]],
    ['in several places, with no hops', '10.99.1.10 is in several places (a, b).', []],
  ])("is not called an internet application for a server's name %s", (_case, summary, hops) => {
    const request = { verdict: 'unknown', summary: '', hops, ports: null } as unknown as PathTraceResult['request'];
    const html = show(answer({ summary, request, destination_name: { name: NAME, address: '10.99.1.10' } }));
    expect(html).toContain(summary);
    expect(html).not.toMatch(/internet/i);
  });

  it('lists the other matching rules of a cloud filter step apart from its text', () => {
    const item = {
      stage: 'security_group',
      status: 'ok',
      where: 'Security groups of instance app-1, inbound',
      text: 'Allowed by web: tcp 443 from 10.0.0.0/8.',
      rules: [{ rule: 'web: tcp 22 from 10.0.0.0/8', action: 'allow', applies: 'other_traffic', note: 'A note.' }],
    };
    const one = (items: unknown[]) =>
      show(answer({ request: { verdict: 'allowed', summary: '', hops: [{ ...hop, items }], ports: null } as unknown as PathTraceResult['request'] }));
    const html = one([item]);
    expect(html).toContain('Other matching rules (1)');
    expect(html).toContain('<li>web: tcp 22 from 10.0.0.0/8 · allow · other traffic only. A note.</li>');
    expect(one([{ ...item, rules: undefined }])).not.toContain('Other matching rules');
  });

  describe('a hop item', () => {
    const rule = (port: number) => ({ rule: `web: tcp ${port}`, action: 'allow', applies: 'other_traffic' });
    const long = 'allowed tcp 22, 80, 443, 3389, 8000-8080, 8443 · udp 53, 123, 161-162 · icmp';
    const ports = (text: string) => ({ allowed: {}, partial: {}, unknown: {}, text });
    const draw = (extra: object) => {
      const item = { stage: 'security_group', status: 'ok', where: 'web', text: 'Allowed by web: tcp 443.', ...extra };
      const request = { verdict: 'allowed', summary: '', hops: [{ ...hop, items: [item] }], ports: null };
      return show(answer({ request: request as unknown as PathTraceResult['request'] }));
    };
    /** The part of the item that is read without opening anything. */
    const visible = (html: string) => html.replace(/<details>.*?<\/details>/g, '');

    it.each([1, 3])('keeps %i other matching rules in a closed section', (count) => {
      const html = draw({ rules: Array.from({ length: count }, (_, n) => rule(1000 + n)), ports: ports('allowed tcp 443') });
      expect(html).toContain(`Other matching rules (${count})</summary>`);
      expect(html.match(/<li>/g)).toHaveLength(count);
      expect(html).not.toMatch(/<details[^>]* open/);
      expect(visible(html)).toContain('Allowed by web: tcp 443.');
      expect(visible(html)).toContain('Ports: allowed tcp 443.');
      expect(visible(html)).not.toContain('web: tcp 1000');
    });

    it('has no section without other rules or a long ports line', () => {
      const html = draw({ ports: ports('allowed tcp 443') });
      expect(html).not.toContain('<details>');
      expect(html).toContain('Ports: allowed tcp 443.');
    });

    it('closes a long ports line away with the other rules', () => {
      const html = draw({ rules: [rule(22)], ports: ports(long) });
      expect(visible(html)).not.toContain(long);
      expect(html).toContain(`Ports: ${long}.</div></details>`);
    });

    it('closes a long ports line away when there are no other rules', () => {
      const html = draw({ ports: ports(long) });
      expect(html).toContain('All ports</summary>');
      expect(html).not.toContain('Other matching rules');
      expect(visible(html)).not.toContain(long);
      expect(html).toContain(long);
    });
  });

  describe('the known ports of the destination', () => {
    const query = { source: '192.0.2.10', destination: '10.0.1.50', protocol: '' };
    const end = (service_ports?: string[]) => ({ address: '10.0.1.50', node: 1, label: 'vpc', site: '', service_ports });
    const draw = (ports: string[] | undefined, onTraffic?: (traffic: string) => void) => {
      state.result = answer({ destination: end(ports) });
      return renderToStaticMarkup(<PathTrace forward={query} backward={null} onTraffic={onTraffic} />);
    };
    const offers = (html: string) => html.match(/Trace \S+ only/g) ?? [];

    it.each([
      ['one', ['tcp/5439'], ['Trace tcp/5439 only']],
      ['several', ['tcp/80', 'tcp/443', 'udp/53'], ['Trace tcp/80 only', 'Trace tcp/443 only', 'Trace udp/53 only']],
      ['none', undefined, []],
    ])('offers a button for each: %s', (_case, ports, expected) => {
      const onTraffic = vi.fn();
      expect(offers(draw(ports, onTraffic))).toEqual(expected);
      expect(onTraffic).not.toHaveBeenCalled();
    });

    it('offers nothing while the Traffic box holds something', () => {
      expect(offers(draw(['tcp/5439']))).toEqual([]);
    });

    it('says how many ports are left out of a long list', () => {
      const html = draw(Array.from({ length: 8 }, (_, n) => `tcp/${9000 + n}`), vi.fn());
      expect(offers(html)).toHaveLength(6);
      expect(html).toContain('and 2 more known ports');
    });

    it('fills the Traffic box with the port of the button selected, as the box reads it', () => {
      const onTraffic = vi.fn();
      const row = PortOffers({ ports: ['tcp/80', 'tcp/5439'], onTraffic }) as ReactElement<{ children: ReactNode[] }>;
      const buttons = row.props.children[0] as unknown as ReactElement<{ onClick: () => void }>[];
      expect(onTraffic).not.toHaveBeenCalled();
      buttons[1].props.onClick();
      expect(onTraffic.mock.calls).toEqual([['tcp/5439']]);
      expect(parseTraffic('tcp/5439')).toEqual({ protocol: 'tcp', port: 5439 });
    });
  });

  const owner = {
    provider: 'azure',
    kind: 'Load balancer',
    name: 'web-lb',
    network: 'prod-vnet',
    account_term: 'subscription',
    account: 'Production',
    account_id: 'sub-1',
  };
  const lookup = {
    name: NAME,
    addresses: ['203.0.113.7', '203.0.113.8'],
    canonical_name: 'edge.example.net',
    address: '203.0.113.7',
    owners: [owner],
    note: '',
  };

  it('shows what the name resolved to and which resource owns the address', () => {
    const html = show(answer({ lookup }));
    expect(html).toContain('203.0.113.7, 203.0.113.8 (traced 203.0.113.7); canonical name edge.example.net.');
    expect(html).toContain('Load balancer web-lb, network prod-vnet, subscription Production (sub-1).');
  });

  it('names every resource that holds the address', () => {
    const owners = [owner, { ...owner, name: 'web-lb-http' }];
    const html = show(answer({ lookup: { ...lookup, owners } }));
    expect(html).toContain('(1 of 2)</strong>: Load balancer web-lb,');
    expect(html).toContain('(2 of 2)</strong>: Load balancer web-lb-http,');
  });

  it.each([
    ['not owned', { ...lookup, owners: [], note: 'No collected cloud resource owns 203.0.113.7.' }],
    ['failed', { ...lookup, addresses: [], canonical_name: null, address: null, owners: [], note: `${NAME} could not be looked up.` }],
  ])('says why no resource is named: %s', (_case, found) => {
    for (const applies of [true, false]) {
      const html = show(answer({ applies, lookup: found }));
      expect(html).toContain(found.note);
      expect(html).not.toContain('belongs to');
    }
  });

  it('says which Azure DNS record sets the name, and warns when it points elsewhere', () => {
    const record = {
      name: NAME,
      record: 'www',
      type: 'CNAME',
      values: ['edge.example.org'],
      alias: false,
      zone: 'example.com',
      private: false,
      subscription: 'Production',
      subscription_id: 'sub-1',
    };
    const warning = 'The A record edge in zone example.org points at 192.0.2.9, but the lookup gave 203.0.113.7.';
    const html = show(answer({ lookup: { ...lookup, dns: { records: [record], warnings: [warning], notes: [] } } }));
    expect(html).toContain(
      `<strong>${NAME} is set by</strong>: CNAME record www in Azure public DNS zone example.com, ` +
        'subscription Production (sub-1), pointing at edge.example.org.',
    );
    expect(html).toContain(`⚠ ${warning}`);
  });

  it('says when the record is managed outside the collected Azure zones', () => {
    const note = `The DNS record for ${NAME} is managed outside the collected Azure zones.`;
    for (const applies of [true, false]) {
      const html = show(answer({ applies, lookup: { ...lookup, dns: { records: [], warnings: [], notes: [note] } } }));
      expect(html).toContain(note);
      expect(html).not.toContain('is set by');
    }
  });

  it('is an internet application when the trace says so', () => {
    const app = { name: NAME, domain: NAME, address: '203.0.113.7', categories: [] };
    const html = show(answer({ destination_app: app }));
    expect(html).toContain(OUT);
    expect(html).toContain('<strong>Internet application</strong>');
  });
});
