import { describe, expect, it } from 'vitest';

import { choiceOf, choiceValue, parseBandwidth, typeLabel } from './interfaceChoices';

describe('interface choices helpers', () => {
  it('labels a type by its name and number', () => {
    expect(typeLabel(6, { '6': 'ethernetCsmacd' })).toBe('ethernetCsmacd (6)');
    expect(typeLabel(999)).toBe('999');
    expect(typeLabel(null)).toBe('');
  });

  it('maps the monitored choice both ways', () => {
    expect(choiceOf(null)).toBe('rules');
    expect(choiceOf(true)).toBe('always');
    expect(choiceOf(false)).toBe('never');
    expect(choiceValue('rules')).toBeNull();
    expect(choiceValue('always')).toBe(true);
    expect(choiceValue('never')).toBe(false);
  });

  it('reads a bandwidth: empty is none, a bad one is undefined', () => {
    expect(parseBandwidth(' ')).toBeNull();
    expect(parseBandwidth('2.5')).toBe(2.5);
    expect(parseBandwidth('0')).toBeUndefined();
    expect(parseBandwidth('fast')).toBeUndefined();
  });
});
