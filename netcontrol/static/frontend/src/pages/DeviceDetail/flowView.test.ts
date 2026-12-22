// The device Flow tab's URL parameters (MP-07) and the links to an
// interface's top talkers from an alert.
import { describe, expect, it } from 'vitest';

import { alertFlowLink } from '@/pages/Monitoring/alertDetailParts';

import { flowTalkersPath, flowWindowCut, parseFlowIfIndex, parseFlowIfName, parseFlowView, parseFlowWindow } from './flowView';

describe('flowView', () => {
  it('builds the link to an interface’s top talkers', () => {
    expect(flowTalkersPath(5, 'Gi0/2')).toBe('/devices/5/flow?if=Gi0%2F2');
    expect(flowTalkersPath(5, 'Gi0/2', '24h')).toBe('/devices/5/flow?if=Gi0%2F2&window=24h');
  });

  it('accepts only known views, windows and whole-number indexes', () => {
    expect(parseFlowView('interfaces')).toBe('interfaces');
    expect(parseFlowView('nope')).toBeNull();
    expect(parseFlowWindow('7d')).toBe('7d');
    expect(parseFlowWindow('90d')).toBeNull();
    expect(parseFlowIfIndex('12')).toBe(12);
    expect(parseFlowIfIndex('1x')).toBeNull();
    expect(parseFlowIfName('  ')).toBeNull();
    expect(parseFlowIfName('x'.repeat(300))).toHaveLength(200);
  });

  it('says when the server cut the window', () => {
    expect(flowWindowCut(168, 48)).toBe(true);
    expect(flowWindowCut(24, 24)).toBe(false);
    expect(flowWindowCut(24, undefined)).toBe(false);
  });
});

describe('alertFlowLink', () => {
  const now = Date.parse('2026-12-10T12:00:00Z');
  const alert = { host_id: 5, metric: 'if_utilization_pct', created_at: '2026-12-10 09:00:00' };

  it('opens the top talkers of a traffic alert’s interface over its chart window', () => {
    expect(alertFlowLink(alert, 'Gi0/2', now)).toBe('/devices/5/flow?if=Gi0%2F2&window=6h');
    expect(alertFlowLink({ ...alert, metric: 'if_in_rate_bps' }, 'Gi0/2', now)).toContain('if=Gi0%2F2');
  });

  it('is null for another metric, no interface or no device', () => {
    expect(alertFlowLink({ ...alert, metric: 'if_down' }, 'Gi0/2', now)).toBeNull();
    expect(alertFlowLink(alert, null, now)).toBeNull();
    expect(alertFlowLink({ ...alert, host_id: null }, 'Gi0/2', now)).toBeNull();
  });
});
