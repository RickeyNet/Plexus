import { describe, expect, it } from 'vitest';

import {
  INTERFACE_METRIC_OPTIONS,
  interfaceRuleFields,
  interfaceScopeText,
  isInterfaceMetric,
} from './interfaceRules';

describe('isInterfaceMetric', () => {
  it('knows the per-interface metrics and nothing else', () => {
    expect(INTERFACE_METRIC_OPTIONS.map((o) => o.value)).toEqual([
      'if_down',
      'if_utilization_pct',
      'if_in_rate_bps',
      'if_out_rate_bps',
      'if_in_errors_rate',
      'if_out_errors_rate',
      'if_in_discards_rate',
      'if_out_discards_rate',
      'if_in_crc_errors_rate',
      'if_in_broadcast_pkts_rate',
      'if_out_broadcast_pkts_rate',
      'if_in_multicast_pkts_rate',
      'if_out_multicast_pkts_rate',
      'lacp_active_members',
      'if_utilization_p95',
      'if_days_to_threshold',
    ]);
    for (const o of INTERFACE_METRIC_OPTIONS) expect(isInterfaceMetric(o.value)).toBe(true);
    expect(isInterfaceMetric('interface_down')).toBe(false);
    expect(isInterfaceMetric('cpu')).toBe(false);
    expect(isInterfaceMetric('custom_if_down')).toBe(false);
  });
});

describe('interfaceRuleFields', () => {
  it('sends the scope and the trimmed glob for an interface metric', () => {
    expect(interfaceRuleFields('if_utilization_pct', 'critical', '  Te* ')).toEqual({
      interface_scope: 'critical',
      interface_match: 'Te*',
    });
    expect(interfaceRuleFields('if_down', 'all', '')).toEqual({ interface_scope: 'all', interface_match: '' });
    expect(interfaceRuleFields('if_down', 'bogus', '')).toEqual({ interface_scope: 'all', interface_match: '' });
  });

  it('clears both for any other metric', () => {
    expect(interfaceRuleFields('cpu', 'critical', 'Te*')).toEqual({ interface_scope: '', interface_match: '' });
  });
});

describe('interfaceScopeText', () => {
  it('describes the interface selection of an interface rule', () => {
    expect(interfaceScopeText({ metric: 'if_down', interface_scope: 'critical', interface_match: 'Te*' })).toBe(
      ' · Interfaces: critical, Te*',
    );
    expect(interfaceScopeText({ metric: 'if_in_errors_rate', interface_scope: 'all', interface_match: '' })).toBe(
      ' · Interfaces: all',
    );
  });

  it('is empty for a device metric', () => {
    expect(interfaceScopeText({ metric: 'cpu', interface_scope: '', interface_match: '' })).toBe('');
    expect(interfaceScopeText({ metric: 'cpu' })).toBe('');
  });
});
