import { Suspense, useId, type ReactNode } from 'react';

import { PageLoader } from '@/components/PageLoader';
import { lazyNamed } from '@/lib/lazyNamed';
import { useParamFilter } from '@/lib/useLinkedParam';

import { RulesTab } from './RulesTab';
import { RULE_KINDS, RULE_KIND_PARAM, parseRuleKind, showsRuleKind, type RuleKind } from './configureTabs';

// The metric rules ship with Configure; the other kinds are their own chunks,
// fetched when first shown.
const BaselineRulesTab = lazyNamed(() => import('./BaselineRulesTab'), 'BaselineRulesTab');
const RunningChecksTab = lazyNamed(() => import('./RunningChecksTab'), 'RunningChecksTab');
const DesignChecksTab = lazyNamed(() => import('./DesignChecksTab'), 'DesignChecksTab');
const SyslogRulesTab = lazyNamed(() => import('./SyslogRulesTab'), 'SyslogRulesTab');
const TrapRulesSection = lazyNamed(() => import('./TrapRulesSection'), 'TrapRulesSection');
const AlertFeedsTab = lazyNamed(() => import('./AlertFeedsTab'), 'AlertFeedsTab');
const GroupingRulesTab = lazyNamed(() => import('./GroupingRulesTab'), 'GroupingRulesTab');

const SECTIONS: Record<RuleKind, () => ReactNode> = {
  metric: () => <RulesTab />,
  baseline: () => <BaselineRulesTab />,
  state: () => <RunningChecksTab />,
  design: () => <DesignChecksTab />,
  syslog: () => <SyslogRulesTab />,
  trap: () => <TrapRulesSection />,
  feed: () => <AlertFeedsTab />,
  grouping: () => <GroupingRulesTab />,
};

/**
 * Monitoring > Configure > Rules: everything that raises an alert, by kind
 * (`?kind=`, `RULE_KINDS`): the alert rules on polled metrics, the
 * baseline deviation rules, the running state checks, the design checks
 * (several devices compared with each other), the syslog
 * rules (with the messages received), the SNMP trap rules and the vendor
 * alert feeds; and the grouping rules, which join alerts into incidents.
 * No Kind: every kind, one section each. Each rule that raises alerts shows
 * its open ones as a link to the Alerts list filtered to them.
 */
export function ConfigureRulesTab() {
  const id = useId();
  const [kind, setKind] = useParamFilter(RULE_KIND_PARAM, parseRuleKind);
  const shown = RULE_KINDS.filter((k) => showsRuleKind(kind, k.key));

  return (
    <div className="stack">
      <div className="toolbar">
        <label className="form-label" htmlFor={`${id}-kind`} style={{ margin: 0 }}>Kind</label>
        <select
          id={`${id}-kind`}
          className="form-select form-select-sm"
          style={{ width: 'auto' }}
          value={kind ?? ''}
          onChange={(e) => setKind(e.target.value || null)}
        >
          <option value="">All kinds</option>
          {RULE_KINDS.map((k) => (
            <option key={k.key} value={k.key}>{k.label}</option>
          ))}
        </select>
      </div>
      {shown.map((k) => (
        <section key={k.key} aria-labelledby={`${id}-${k.key}`}>
          <h3 id={`${id}-${k.key}`} style={{ margin: '0 0 var(--space-2)' }}>{k.label}</h3>
          <Suspense fallback={<PageLoader />}>{SECTIONS[k.key]()}</Suspense>
        </section>
      ))}
    </div>
  );
}
