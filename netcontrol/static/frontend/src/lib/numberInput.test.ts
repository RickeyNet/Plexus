import { describe, expect, it } from 'vitest';

import { parseBoundedInt, parseFiniteNumber } from './numberInput';

describe('parseBoundedInt', () => {
  it('returns in-range integers unchanged', () => {
    expect(parseBoundedInt('1', 1, 8, 4)).toBe(1);
    expect(parseBoundedInt(' 6 ', 1, 8, 4)).toBe(6);
    expect(parseBoundedInt('0', 0, 5, 2)).toBe(0);
  });

  it('clamps out-of-range values to the bounds', () => {
    expect(parseBoundedInt('0', 1, 8, 4)).toBe(1);
    expect(parseBoundedInt('-3', 1, 8, 4)).toBe(1);
    expect(parseBoundedInt('99', 1, 8, 4)).toBe(8);
  });

  it('falls back when the field is blank or not a number', () => {
    expect(parseBoundedInt('', 1, 8, 4)).toBe(4);
    expect(parseBoundedInt('   ', 1, 8, 4)).toBe(4);
    expect(parseBoundedInt('abc', 0, 5, 2)).toBe(2);
  });

  it('truncates decimals', () => {
    expect(parseBoundedInt('2.9', 1, 8, 4)).toBe(2);
  });
});

describe('parseFiniteNumber', () => {
  it('reads decimals, zero and exponents', () => {
    expect(parseFiniteNumber(' 12.5 ')).toBe(12.5);
    expect(parseFiniteNumber('0')).toBe(0);
    expect(parseFiniteNumber('1e6')).toBe(1_000_000);
  });

  it('refuses blank text and text that is not wholly a number', () => {
    expect(parseFiniteNumber('')).toBeNull();
    expect(parseFiniteNumber('   ')).toBeNull();
    expect(parseFiniteNumber('12abc')).toBeNull();
    expect(parseFiniteNumber('Infinity')).toBeNull();
  });

  it('refuses values below the minimum', () => {
    expect(parseFiniteNumber('-1', 0)).toBeNull();
    expect(parseFiniteNumber('0', 0)).toBe(0);
    expect(parseFiniteNumber('-1')).toBe(-1);
  });
});
