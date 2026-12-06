import { describe, expect, it } from 'vitest';

import { maxOf, minOf } from './extent';

describe('maxOf and minOf', () => {
  it('give the largest and the smallest value', () => {
    expect(maxOf([3, -1, 7, 2])).toBe(7);
    expect(minOf([3, -1, 7, 2])).toBe(-1);
  });

  it('skip values that are not finite', () => {
    expect(maxOf([Number.NaN, 4, Number.POSITIVE_INFINITY])).toBe(4);
    expect(minOf([Number.NaN, 4, Number.NEGATIVE_INFINITY])).toBe(4);
  });

  it('give the fallback for a list with no finite value', () => {
    expect(maxOf([])).toBe(0);
    expect(minOf([Number.NaN], -1)).toBe(-1);
  });

  it('take a list too long to spread into a call', () => {
    const values = Array.from({ length: 300_000 }, (_, i) => i);
    expect(maxOf(values)).toBe(299_999);
    expect(minOf(values)).toBe(0);
  });
});
