import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { AggregateNextFree, NextFreeBlocks } from './NextFreePrefix';

const state = vi.hoisted(() => ({
  answer: { isError: false, isPending: false, error: null, data: undefined } as Record<string, unknown>,
  lookups: [] as unknown[],
}));

vi.mock('@/api/ipam', () => ({
  useNextPrefix: (lookup: unknown) => {
    state.lookups.push(lookup);
    return lookup === null ? { isError: false, isPending: true, data: undefined } : state.answer;
  },
  useDefineNextPrefix: () => ({ isPending: false, mutateAsync: async () => ({}) }),
}));

const answer = (prefixes: string[]) => ({
  isError: false,
  isPending: false,
  error: null,
  data: { parent: '198.51.100.0/24', aggregate_id: 5, length: 26, vrf: '', namespace_id: 1, prefixes },
});
const LOOKUP = { parent: '198.51.100.0/24', length: 26 };

describe('next free subnet', () => {
  beforeEach(() => {
    state.answer = answer([]);
    state.lookups = [];
  });

  it('shows the hint until there is something to look up', () => {
    const html = renderToStaticMarkup(<NextFreeBlocks lookup={null} hint="Enter a parent range." />);
    expect(html).toContain('Enter a parent range.');
    expect(state.lookups).toEqual([null]);
  });

  it('lists the first free block and the ones after it', () => {
    state.answer = answer(['198.51.100.64/26', '198.51.100.192/26']);
    const html = renderToStaticMarkup(<NextFreeBlocks lookup={LOOKUP} hint="" />);
    expect(html).toContain('<code>198.51.100.64/26</code>');
    expect(html).toContain('Then 198.51.100.192/26');
    // A lookup asks for a few blocks.
    expect(state.lookups).toEqual([{ ...LOOKUP, count: 4 }]);
  });

  it('says when the range is full', () => {
    expect(renderToStaticMarkup(<NextFreeBlocks lookup={LOOKUP} hint="" />)).toContain(
      'No free /26 is left in 198.51.100.0/24.',
    );
  });

  it('shows why the server refused the lookup', () => {
    state.answer = { isError: true, isPending: false, data: undefined, error: new Error('Unknown VRF namespace.') };
    expect(renderToStaticMarkup(<NextFreeBlocks lookup={LOOKUP} hint="" />)).toContain('Unknown VRF namespace.');
  });

  it('lets admins define the next free block of an aggregate', () => {
    const html = renderToStaticMarkup(
      <AggregateNextFree aggregate={{ id: 5, prefix: '198.51.100.0/22' }} canDefine />,
    );
    // A /24 is the first length offered inside a larger IPv4 aggregate.
    expect(html).toContain('value="24"');
    expect(html).toContain('Define next free /24');
    expect(html).toContain('Description');
  });

  it('shows others the suggestion without the define action', () => {
    const html = renderToStaticMarkup(
      <AggregateNextFree aggregate={{ id: 5, prefix: '198.51.100.0/22' }} canDefine={false} />,
    );
    expect(html).toContain('Prefix length');
    expect(html).toContain('An admin can define it as a subnet.');
    expect(html).not.toContain('Define next free');
    expect(html).not.toContain('Description');
  });
});
