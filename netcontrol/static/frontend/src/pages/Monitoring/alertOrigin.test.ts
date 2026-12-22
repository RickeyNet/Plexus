// alertOrigin: the "What raised it" line of the alert detail page.
import { describe, expect, it } from 'vitest';

import type { AlertRuleSummary } from '@/api/monitoring';

import { alertOrigin } from './alertOrigin';
import { ALERT_SOURCES } from './helpers';

const RULE: AlertRuleSummary = { id: 4, name: 'Branch CPU high', metric: 'cpu', operator: '>=', value: 85, severity: 'warning' };

describe('alertOrigin', () => {
  it('names the poller for a host down or unreachable', () => {
    const down = alertOrigin({ alert_type: 'status', metric: 'host_down', rule_id: null }, null);
    expect(down).toContain('reported this device down');
    expect(down).toContain('Host down after (polls)');
    expect(down).toContain('root cause');
    const behind = alertOrigin({ alert_type: 'status', metric: 'host_unreachable', rule_id: null }, null);
    expect(behind).toContain('unreachable behind the down device');
  });

  it('names the rule and its condition, or its number when the rule is not readable', () => {
    expect(alertOrigin({ alert_type: 'threshold', metric: 'cpu', rule_id: 4 }, RULE)).toBe(
      'The alert rule "Branch CPU high": a poll of this device found cpu >= 85.',
    );
    expect(alertOrigin({ alert_type: 'threshold', metric: 'cpu', rule_id: 4 }, null)).toContain('Alert rule #4');
  });

  it('tells a trap from a syslog message and an SLA evaluation', () => {
    expect(alertOrigin({ alert_type: 'trap', metric: 'trap_link_down', rule_id: null }, null)).toContain('SNMP trap');
    expect(alertOrigin({ alert_type: 'syslog', metric: 'syslog_bgp_down', rule_id: null }, null)).toContain(
      'syslog message',
    );
    expect(alertOrigin({ alert_type: 'sla_breach', metric: 'sla_uptime', rule_id: null }, null)).toContain(
      'SLA evaluation',
    );
  });

  it('names the running state check', () => {
    expect(alertOrigin({ alert_type: 'running_check', metric: 'running_check_4', rule_id: null }, null)).toContain(
      'A running state check',
    );
  });

  it('names the integration feed of every alert source', () => {
    for (const source of ALERT_SOURCES.filter((s) => s.key !== 'topology')) {
      expect(alertOrigin({ alert_type: 'vendor_alert', metric: `${source.key} connectivity`, rule_id: null }, null)).toBe(
        `The ${source.label} alert feed reported this on the device or resource matched to this inventory device.`,
      );
    }
    for (const metric of ['topology device', 'topology failover', 'topology certificate']) {
      expect(alertOrigin({ alert_type: 'topology_availability', metric, rule_id: null }, null)).toContain(
        'Integration availability',
      );
    }
    // A metric that only starts with a source key is not that source's.
    expect(alertOrigin({ alert_type: 'threshold', metric: 'catomatic', rule_id: null }, null)).toBe(
      'Alert type: threshold.',
    );
  });

  it('shows the raw alert type of any other alert', () => {
    expect(alertOrigin({ alert_type: 'dhcp_pool', metric: 'dhcp_pool_full', rule_id: null }, null)).toBe(
      'Alert type: dhcp_pool.',
    );
    expect(alertOrigin({ metric: 'cpu', rule_id: null }, null)).toBe('Alert type: unknown.');
  });
});
