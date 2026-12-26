import type { GroupingRuleBody, GroupingTestResult } from '@/api/groupingRules';
import { SeverityBadge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DeviceLink } from '@/components/DeviceLink';
import { formatBackendDateTime } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';

/** What a tested grouping rule would have grouped, newest incident first. */
export function GroupingTestResults({ rule, result }: { rule: GroupingRuleBody; result: GroupingTestResult }) {
  const unknown = [...new Set([
    ...(result.alerts_a === 0 ? [rule.alert_a] : []),
    ...(result.alerts_b === 0 ? [rule.alert_b] : []),
  ])];
  return (
    <section aria-label="Test result" aria-live="polite" style={{ marginTop: '0.75rem' }}>
      <strong>
        {result.group_count === 0
          ? `Last ${result.days} days: nothing would have been grouped.`
          : `Last ${result.days} days: ${countLabel(result.alert_count, 'alert', 'alerts')} would have been grouped into ${countLabel(result.group_count, 'incident', 'incidents')}.`}
      </strong>
      <div className="text-muted" style={{ fontSize: '0.85em' }}>
        {`${rule.alert_a}: ${countLabel(result.alerts_a, 'alert', 'alerts')} · ${rule.alert_b}: ${countLabel(result.alerts_b, 'alert', 'alerts')}`}
      </div>
      {unknown.length > 0 && (
        <Callout tone="warning">
          {`No alert in the last ${result.days} days goes by ${unknown.join(' or ')}. Check the spelling.`}
        </Callout>
      )}
      {result.truncated && (
        <Callout tone="warning">There were too many alerts to read them all: only the newest were tested.</Callout>
      )}
      {result.groups.map((group, i) => (
        <details key={group.alerts[0]?.id ?? i} open={i === 0} style={{ marginTop: '0.4rem' }}>
          <summary>
            <SeverityBadge severity={group.severity}>{group.severity}</SeverityBadge>{' '}
            <strong>{group.title}</strong>
            <span className="text-muted" style={{ fontSize: '0.85em', marginLeft: '0.4rem' }}>
              {`${formatBackendDateTime(group.opened_at)} · ${countLabel(group.alert_count, 'alert', 'alerts')} on ${countLabel(group.hosts, 'device', 'devices')}`}
            </span>
          </summary>
          <ul style={{ fontSize: '0.85em', margin: '0.3rem 0' }}>
            {group.alerts.map((a) => (
              <li key={a.id}>
                {`${formatBackendDateTime(a.created_at)} · `}
                <DeviceLink hostId={a.host_id} name={a.hostname} />
                {` · ${a.rule_name || a.metric || a.alert_type}`}
                {a.message && <span className="text-muted">{` · ${a.message}`}</span>}
              </li>
            ))}
            {group.alert_count > group.alerts.length && (
              <li className="text-muted">{`${group.alert_count - group.alerts.length} more not shown`}</li>
            )}
          </ul>
        </details>
      ))}
      {result.group_count > result.groups.length && (
        <div className="text-muted" style={{ fontSize: '0.85em', marginTop: '0.4rem' }}>
          {`Showing the newest ${result.groups.length} of ${result.group_count} incidents.`}
        </div>
      )}
    </section>
  );
}
