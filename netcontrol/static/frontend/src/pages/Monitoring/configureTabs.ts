// Sub-tabs of Monitoring -> Configure, kept apart from ConfigureTab.tsx so the
// gating can be unit tested (component files may only export components).
// The old paths of the sub-tabs folded into the five: MOVED_MONITORING_PATHS
// (monitoringTabs.ts).

export type ConfigureSubTab = 'rules' | 'suppressions' | 'not-monitored' | 'sla-targets' | 'oid-profiles' | 'device-definitions' | 'graphs';

/** Where Monitoring > Configure is: Rules (its first sub-tab) here, the others at `<base>/<key>`. */
export const CONFIGURE_BASE = '/monitoring/configure';

// Everything that configures what Monitoring collects and alerts on. The
// first six are served by monitoring-gated endpoints; Graphs (the graph
// templates, host templates and graph trees, formerly the standalone Graphs
// page at /graph-templates) by the graph-templates router.
export const CONFIGURE_TABS: { key: ConfigureSubTab; label: string; feature: string }[] = [
  { key: 'rules', label: 'Rules', feature: 'monitoring' },
  { key: 'suppressions', label: 'Suppressions', feature: 'monitoring' },
  { key: 'not-monitored', label: 'Not monitored', feature: 'monitoring' },
  { key: 'sla-targets', label: 'SLA Targets', feature: 'monitoring' },
  { key: 'oid-profiles', label: 'OID Profiles', feature: 'monitoring' },
  { key: 'device-definitions', label: 'Device definitions', feature: 'monitoring' },
  { key: 'graphs', label: 'Graphs', feature: 'graph-templates' },
];

/**
 * The Configure tab's gate: every feature one of its sub-tabs needs, so the
 * tab shows when any sub-tab would (and hides only when all are hidden).
 */
export const CONFIGURE_FEATURES: string[] = [...new Set(CONFIGURE_TABS.map((t) => t.feature))];

/**
 * The kinds of Configure > Rules (`?kind=`): the alert rules on polled
 * metrics, the baseline deviation rules (a metric against the range learned
 * as normal for its hour), the running state checks (what a device reports
 * now against an expected value), the design checks (how several devices
 * compare with each other, on the stored data), the syslog rules, the SNMP trap rules, and the vendor alert feeds
 * (their settings, Poll Now and the Cato checks' Run Check; moved here from
 * the old Vendor alerts sub-tab of Alerts by MC-08), and the grouping rules
 * (which alerts share an incident). No `?kind=`: every kind.
 */
export type RuleKind = 'metric' | 'baseline' | 'state' | 'design' | 'syslog' | 'trap' | 'feed' | 'grouping';

export const RULE_KINDS: readonly { key: RuleKind; label: string }[] = [
  { key: 'metric', label: 'Metric rules' },
  { key: 'baseline', label: 'Baseline rules' },
  { key: 'state', label: 'Running state checks' },
  { key: 'design', label: 'Design checks' },
  { key: 'syslog', label: 'Syslog rules' },
  { key: 'trap', label: 'Trap rules' },
  { key: 'feed', label: 'Vendor alert feeds' },
  { key: 'grouping', label: 'Grouping rules' },
];

/** The Kind filter's query parameter. */
export const RULE_KIND_PARAM = 'kind';

/** `?kind=`: a `RULE_KINDS` key, else null (every kind). */
export function parseRuleKind(value: string | null): RuleKind | null {
  return RULE_KINDS.some((k) => k.key === value) ? (value as RuleKind) : null;
}

/** Whether Rules shows the section of `kind` under the Kind filter `filter` (null: every kind). */
export function showsRuleKind(filter: RuleKind | null, kind: RuleKind): boolean {
  return filter == null || filter === kind;
}

/** Configure > Rules narrowed to one kind. */
export function ruleKindPath(kind: RuleKind): string {
  return `${CONFIGURE_BASE}?${RULE_KIND_PARAM}=${kind}`;
}
