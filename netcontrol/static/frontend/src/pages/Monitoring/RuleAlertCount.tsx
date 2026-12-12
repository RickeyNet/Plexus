import { Link } from 'react-router';

import { LoadingState } from '@/components/LoadingState';
import { formatCount } from '@/lib/formatCount';

import { ruleOpenAlerts, type RuleAlertsKey, type RuleOpenAlerts } from './ruleAlerts';

/**
 * How many open (unacknowledged) alerts a rule raised, as a link to the
 * Alerts list filtered to them (monitoring-ux rule 5); "0" when none, a
 * spinner while the counts load, "-" when they could not be read.
 */
export function RuleAlertCount({ counts, rule, name }: { counts: RuleOpenAlerts; rule: RuleAlertsKey; name: string }) {
  if (counts.isPending) return <LoadingState variant="inline" text="" />;
  const open = ruleOpenAlerts(counts.data, rule);
  if (!open) return <span className="text-muted">{counts.data ? '0' : '-'}</span>;
  return (
    <Link to={open.to} aria-label={`${formatCount(open.count)} open alerts of ${name || 'this rule'}`}>
      {formatCount(open.count)} open
    </Link>
  );
}
