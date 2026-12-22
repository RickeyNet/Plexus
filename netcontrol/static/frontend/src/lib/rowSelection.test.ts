// Tests of the row selection rule: ticked AND listed, and the header checkbox state.
import { describe, expect, it } from 'vitest';

import { headerCheck, listedSelection, withKey } from './rowSelection';

describe('listedSelection', () => {
  it('keeps only the ticked keys that are listed now', () => {
    expect([...listedSelection(new Set(['a', 'b', 'c']), ['b', 'c', 'd'])]).toEqual(['b', 'c']);
  });

  it('is empty when nothing ticked is listed', () => {
    expect(listedSelection(new Set(['a']), ['b']).size).toBe(0);
    expect(listedSelection(new Set(['a']), []).size).toBe(0);
  });
});

describe('withKey', () => {
  it('adds or removes one key without changing the set it is given', () => {
    const start = new Set([1, 2]);
    expect([...withKey(start, 3, true)]).toEqual([1, 2, 3]);
    expect([...withKey(start, 1, false)]).toEqual([2]);
    expect([...start]).toEqual([1, 2]);
  });
});

describe('headerCheck', () => {
  it('is none, some or all of the rows listed', () => {
    expect(headerCheck(0, 5)).toBe('none');
    expect(headerCheck(2, 5)).toBe('some');
    expect(headerCheck(5, 5)).toBe('all');
    expect(headerCheck(0, 0)).toBe('none');
  });
});
