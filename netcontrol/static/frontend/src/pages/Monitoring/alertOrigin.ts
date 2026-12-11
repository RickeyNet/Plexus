/**
 * "What raised it" on the alert detail page: one plain line on where an
 * alert came from, read from its metric, alert type and rule. Each origin
 * below is one the backend really produces (the file named beside it);
 * any other alert shows its raw alert type. Pure, unit tested in
 * alertOrigin.test.ts.
 */
import type { AlertRuleSummary, MonitoringAlert } from '@/api/monitoring';

import { ALERT_SOURCES } from './helpers';

type OriginAlert = Pick<MonitoringAlert, 'alert_type' | 'metric' | 'rule_id'>;

// The integration whose alert this is: its metric starts with the source
// key and a space (routes/db/monitoring.py `_alerts_where`).
function alertSource(metric: string): { key: string; label: string } | undefined {
  return ALERT_SOURCES.find((s) => metric.startsWith(`${s.key} `));
}

export function alertOrigin(alert: OriginAlert, rule: AlertRuleSummary | null): string {
  const metric = alert.metric ?? '';
  // _evaluate_host_reachability (netcontrol/routes/monitoring.py) with
  // netcontrol/host_reachability.py, after each poll sweep.
  if (metric === 'host_down') {
    return (
      'The poller reported this device down: its last polls failed in a row (Settings > Monitoring > ' +
      'Host down after (polls)), and it is the root cause, not behind another down device.'
    );
  }
  if (metric === 'host_unreachable') {
    return (
      'The poller reported this device down, but every neighbor and parent on the way to it is down too: ' +
      'it is unreachable behind the down device the message names.'
    );
  }
  // _evaluate_alerts_for_poll / _evaluate_interface_rule: the user's alert rules.
  if (alert.rule_id) {
    if (rule) {
      return `The alert rule "${rule.name}": a poll of this device found ${rule.metric} ${rule.operator} ${rule.value}.`;
    }
    return `Alert rule #${alert.rule_id}: a poll of this device met its condition (the rule is not available to you).`;
  }
  // netcontrol/trap_rules.py and netcontrol/syslog_rules.py (apply_actions).
  if (alert.alert_type === 'trap') {
    return 'An SNMP trap from this device matched a trap rule (Monitoring > Configure > Syslog Rules).';
  }
  if (alert.alert_type === 'syslog') {
    return 'A syslog message from this device matched a syslog rule (Monitoring > Configure > Syslog Rules).';
  }
  // The scheduled SLA evaluation of hosts, services and integration entities.
  if (alert.alert_type === 'sla_breach') {
    return (
      'The scheduled SLA evaluation: the value measured over an SLA target\'s window is past the target ' +
      '(warning) or past its warning value (critical).'
    );
  }
  const source = alertSource(metric);
  // netcontrol/routes/topology_availability.py: `topology <entity type>`,
  // `topology failover`, `topology certificate`.
  if (source?.key === 'topology') {
    return (
      'Integration availability: a device, site or link an integration collects, matched to this inventory device, ' +
      'went down or degraded, failed over, or has a certificate near expiry.'
    );
  }
  // netcontrol/routes/meraki_alerts.py and netcontrol/routes/vendor_alerts.py.
  if (source) {
    return `The ${source.label} alert feed reported this on the device or resource matched to this inventory device.`;
  }
  return `Alert type: ${alert.alert_type || 'unknown'}.`;
}
