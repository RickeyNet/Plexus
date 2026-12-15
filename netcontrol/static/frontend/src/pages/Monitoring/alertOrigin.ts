/**
 * "What raised it" on the alert detail page: one plain line on where an
 * alert came from, read from its metric, alert type and rule. Each origin
 * below is one the backend really produces (the file named beside it);
 * any other alert shows its raw alert type. Pure, unit tested in
 * alertOrigin.test.ts.
 */
import type { AlertRuleSummary, MonitoringAlert } from '@/api/monitoring';
import { alertOriginKind } from '@/lib/healthReason';

import { ALERT_SOURCES } from './helpers';

type OriginAlert = Pick<MonitoringAlert, 'alert_type' | 'metric' | 'rule_id'>;

// The sorting of an alert by what raised it is lib/healthReason.ts's
// (`alertOriginKind`), shared with the short reason line.
export function alertOrigin(alert: OriginAlert, rule: AlertRuleSummary | null): string {
  const origin = alertOriginKind(alert, ALERT_SOURCES);
  switch (origin.kind) {
    // _evaluate_host_reachability (netcontrol/routes/monitoring.py) with
    // netcontrol/host_reachability.py, after each poll sweep.
    case 'host_down':
      return (
        'The poller reported this device down: its last polls failed in a row (Settings > Monitoring > ' +
        'Host down after (polls)), and it is the root cause, not behind another down device.'
      );
    case 'host_unreachable':
      return (
        'The poller reported this device down, but every neighbor and parent on the way to it is down too: ' +
        'it is unreachable behind the down device the message names.'
      );
    case 'rule':
      if (rule) {
        return `The alert rule "${rule.name}": a poll of this device found ${rule.metric} ${rule.operator} ${rule.value}.`;
      }
      return `Alert rule #${origin.ruleId}: a poll of this device met its condition (the rule is not available to you).`;
    case 'trap':
      return 'An SNMP trap from this device matched a trap rule (Monitoring > Configure > Rules).';
    case 'syslog':
      return 'A syslog message from this device matched a syslog rule (Monitoring > Configure > Rules).';
    case 'running_check':
      return (
        'A running state check (Monitoring > Configure > Rules, Kind Running state checks): what the device reported ' +
        'is not the value the check expects.'
      );
    case 'sla':
      return (
        'The scheduled SLA evaluation: the value measured over an SLA target\'s window is past the target ' +
        '(warning) or past its warning value (critical).'
      );
    case 'topology':
      return (
        'Integration availability: a device, site or link an integration collects, matched to this inventory device, ' +
        'went down or degraded, failed over, or has a certificate near expiry.'
      );
    case 'feed':
      return `The ${origin.label} alert feed reported this on the device or resource matched to this inventory device.`;
    default:
      return `Alert type: ${origin.alertType}.`;
  }
}
