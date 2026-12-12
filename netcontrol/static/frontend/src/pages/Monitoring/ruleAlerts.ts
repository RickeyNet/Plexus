import type { OpenAlertCountsByRule } from '@/api/monitoring';

import { metricAlertsLink, ruleAlertsLink } from './helpers';

/** The open alert counts of Configure > Rules as a row reads them (`useOpenAlertCountsByRule`). */
export interface RuleOpenAlerts {
  data?: OpenAlertCountsByRule;
  isPending: boolean;
}

/**
 * Which alerts a rule raised: an alert rule (polled metrics) by its id; a
 * syslog or trap rule, which raises no `rule_id`, by its alert metric
 * (`syslog_<key>`, `trap_<key>`).
 */
export type RuleAlertsKey = { ruleId: number } | { metric: string };

/** The open alerts `rule` raised and the Alerts list filtered to them; null when none (or not loaded). */
export function ruleOpenAlerts(
  data: OpenAlertCountsByRule | undefined,
  rule: RuleAlertsKey,
): { count: number; to: string } | null {
  if (!data) return null;
  const count = 'ruleId' in rule ? (data.by_rule[String(rule.ruleId)] ?? 0) : (data.by_metric[rule.metric] ?? 0);
  if (count <= 0) return null;
  return { count, to: 'ruleId' in rule ? ruleAlertsLink(rule.ruleId) : metricAlertsLink(rule.metric) };
}
