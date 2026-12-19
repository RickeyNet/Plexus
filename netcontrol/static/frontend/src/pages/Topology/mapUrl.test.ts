import { describe, expect, it } from 'vitest';

import { groupIsKnown, matchingView, focusPlan, neighborIds, readFocus, readNeighbors, readGroup, readLayout, readOverlays, readViewState, viewParams, viewState } from './mapUrl';

const q = (s: string) => new URLSearchParams(s);

describe('map URL', () => {
  it('reads each part of a view', () => {
    const p = q('group=4&layout=circular&overlay=util,status&host=12');
    expect(readGroup(p)).toBe('4');
    expect(readLayout(p)).toBe('circular');
    expect(readOverlays(p)).toEqual({ util: true, stp: false, status: true });
    expect(readFocus(p)).toBe(12);
  });

  it('reads an empty or invalid URL as the default map', () => {
    for (const s of ['', 'group=abc&layout=bogus&overlay=x,,y&host=-3', 'group=0&host=0', 'host=1e3&group=1.5']) {
      const p = q(s);
      expect(readGroup(p)).toBe('');
      expect(readLayout(p)).toBe('tidy');
      expect(readOverlays(p)).toEqual({ util: false, stp: false, status: false });
      expect(readFocus(p)).toBeNull();
    }
  });

  it('round-trips a view and writes nothing for the defaults', () => {
    const changes = viewParams('4', 'hierarchical-LR', { util: true, stp: true, status: false });
    expect(changes).toEqual({ group: '4', layout: 'hierarchical-LR', overlay: 'util,stp' });
    const p = new URLSearchParams(Object.entries(changes).filter(([, v]) => v) as [string, string][]);
    expect(readGroup(p)).toBe('4');
    expect(readLayout(p)).toBe('hierarchical-LR');
    expect(readOverlays(p)).toEqual({ util: true, stp: true, status: false });
    expect(viewParams('', 'tidy', { util: false, stp: false, status: false })).toEqual({
      group: null,
      layout: null,
      overlay: null,
    });
  });

  it('drops a group the account cannot see once the list is known', () => {
    expect(groupIsKnown('', [1])).toBe(true);
    expect(groupIsKnown('4', undefined)).toBe(true);
    expect(groupIsKnown('4', null)).toBe(true);
    expect(groupIsKnown('4', [1, 4])).toBe(true);
    expect(groupIsKnown('9', [1, 4])).toBe(false);
  });
});

describe('saved views', () => {
  const none = { util: false, stp: false, status: false };

  it('round-trips the group, layout and overlays', () => {
    const state = viewState('4', 'physics', { util: true, stp: false, status: true });
    expect(readViewState(state)).toEqual({ group: '4', layout: 'physics', overlays: { util: true, stp: false, status: true } });
  });

  it('reads an unknown group, layout or overlay as the default', () => {
    expect(readViewState({ group: 'x', layout: 'nope', overlay: ['bogus'] })).toEqual({ group: '', layout: 'tidy', overlays: none });
    expect(readViewState({})).toEqual({ group: '', layout: 'tidy', overlays: none });
  });

  it('finds the view that says the map state now', () => {
    const views = [
      { id: 1, state: { layout: 'circular' } },
      { id: 2, state: { group: '4', layout: 'tidy', overlay: ['stp'] } },
    ];
    expect(matchingView(views, '4', 'tidy', { util: false, stp: true, status: false })?.id).toBe(2);
    expect(matchingView(views, '', 'circular', none)?.id).toBe(1);
    expect(matchingView(views, '', 'tidy', none)).toBeUndefined();
  });

  it('keeps the picked view when two saved views say the same thing', () => {
    const views = [
      { id: 1, state: { layout: 'circular' } },
      { id: 2, state: { layout: 'circular' } },
    ];
    expect(matchingView(views, '', 'circular', none)?.id).toBe(1);
    expect(matchingView(views, '', 'circular', none, 2)?.id).toBe(2);
    expect(matchingView(views, '', 'tidy', none, 2)).toBeUndefined();
    expect(matchingView(views, '', 'circular', none, 99)?.id).toBe(1);
  });
});

describe('map link with neighbors', () => {
  it('reads ?neighbors=1 only', () => {
    expect(readNeighbors(new URLSearchParams('host=4&neighbors=1'))).toBe(true);
    expect(readNeighbors(new URLSearchParams('host=4&neighbors=yes'))).toBe(false);
    expect(readNeighbors(new URLSearchParams('host=4'))).toBe(false);
  });

  it('lists the devices linked to one by the drawn edges, once each', () => {
    const edges = [
      { from: 1, to: 2 },
      { from: 3, to: 1 },
      { from: 1, to: 2 },
      { from: 2, to: 3 },
      { from: 1, to: 1 },
      { from: 1, to: 'ext-a' },
    ];
    expect(neighborIds(edges, 1)).toEqual([2, 3, 'ext-a']);
  });

  it('is empty for a device with no drawn edge (a scoped account or a missing device)', () => {
    expect(neighborIds([{ from: 2, to: 3 }], 1)).toEqual([]);
    expect(neighborIds([], 99)).toEqual([]);
  });
});

describe('focus link plan', () => {
  const edges = [
    { from: 1, to: 2 },
    { from: 1, to: 3 },
    { from: 4, to: 5 },
  ];
  const drawn = (ids: (number | string)[]) => (id: number | string) => ids.includes(id);

  it('lights the device and its neighbors with its own banner, not the search wording', () => {
    const p = focusPlan(edges, drawn([1, 2, 3, 4, 5]), 1, 'core-sw1', true);
    expect(p).toEqual({
      kind: 'focus',
      lit: [1, 2, 3],
      banner: 'core-sw1 and 2 linked devices highlighted. Click one to see its details.',
      notice: null,
    });
    expect(JSON.stringify(p)).not.toContain('matching');
  });

  it('leaves out a neighbor the account cannot see (not drawn) and says "1 linked device"', () => {
    const p = focusPlan(edges, drawn([1, 2]), 1, 'core-sw1', true);
    expect(p).toMatchObject({ kind: 'focus', lit: [1, 2], banner: 'core-sw1 and 1 linked device highlighted. Click one to see its details.' });
  });

  it('reports a device with no drawn neighbor', () => {
    const p = focusPlan(edges, drawn([1]), 1, 'core-sw1', true);
    expect(p).toMatchObject({ kind: 'focus', lit: [1], notice: 'No neighbors of that device are on the map' });
  });

  it('reports a missing or out-of-scope device and lights nothing', () => {
    expect(focusPlan(edges, drawn([2, 3]), 1, 'x', true)).toEqual({
      kind: 'missing',
      notice: 'That device is not on the map with the current filters',
    });
    expect(focusPlan(edges, drawn([]), 99, 'x', false).kind).toBe('missing');
  });

  it('a plain ?host= link lights nothing', () => {
    expect(focusPlan(edges, drawn([1, 2, 3]), 1, 'core-sw1', false)).toEqual({ kind: 'focus', lit: [], banner: null, notice: null });
  });
});
