import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { PathTrace as PathTraceResult } from '@/api/meraki';

import { OffMapLegNote, PathTrace } from './PathTracePanel';
import { appPick } from './paths';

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

  it('is an internet application when the trace says so', () => {
    const app = { name: NAME, domain: NAME, address: '203.0.113.7', categories: [] };
    const html = show(answer({ destination_app: app }));
    expect(html).toContain(OUT);
    expect(html).toContain('<strong>Internet application</strong>');
  });
});
