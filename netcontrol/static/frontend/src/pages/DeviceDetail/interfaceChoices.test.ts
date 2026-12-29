import { describe, expect, it } from 'vitest';

import type { InterfaceChoice } from '@/api/monitoring';

import { choiceOf, choiceValue, parseBandwidth, pendingText, typeLabel, withChoices } from './interfaceChoices';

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

  const choice = (over: Partial<InterfaceChoice>): InterfaceChoice => ({
    if_index: 1,
    name: 'Gi1/0/1',
    alias: '',
    if_type: 6,
    if_type_name: 'ethernetCsmacd',
    status: 'up',
    speed_mbps: 1000,
    monitored: false,
    skip_reason: 'setting',
    rule_reason: '',
    setting_monitored: false,
    in_bandwidth_mbps: null,
    out_bandwidth_mbps: null,
    ...over,
  });

  it('keeps the figures of an interface the latest poll still lists', () => {
    const row = {
      if_index: 1,
      name: 'Gi1/0/1',
      status: 'up',
      speed_mbps: 1000,
      in_rate_bps: 5,
      out_rate_bps: 5,
      utilization_pct: 1,
    };
    const kept = withChoices([row], [choice({})], new Set(['Gi1/0/1']))[0]!;
    expect(kept).toMatchObject({ in_rate_bps: 5 });
    expect('off' in kept ? kept.off : undefined).toBeUndefined();
    expect(withChoices([row], [choice({})], new Set())).toEqual([
      expect.objectContaining({ in_rate_bps: null, status: '', off: 'Left out by its own choice' }),
    ]);
  });

  it('says what a saved choice will do at the next poll', () => {
    expect(pendingText(choice({ setting_monitored: true }))).toBe('Monitored from the next poll');
    expect(pendingText(choice({ setting_monitored: null }))).toBe('Follows the rules from the next poll');
    expect(pendingText(choice({ monitored: true }))).toBe('Left out from the next poll');
    expect(pendingText(choice({}))).toBe('');
  });
});
