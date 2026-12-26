import { useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import {
  type ListedTopologyRule,
  useDeleteTopologyRule,
  useSetTopologyRuleEnabled,
  useTopologyAvailabilitySummary,
  useTopologyRules,
} from '@/api/monitoring';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { formatCount } from '@/lib/formatCount';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

import {
  EMPTY_RULE_FORM,
  type RuleFormValues,
  matchedNames,
  ruleConditionLines,
  ruleFormValues,
} from './topologyRules';
import { TopologyRuleModal } from './TopologyRuleModal';

/**
 * Monitoring > Configure > Not monitored: the rules that leave collected
 * entities out, each with what it matches now, who added it and why.
 */
export function NotMonitoredTab() {
  const rules = useTopologyRules();
  const orgs = useTopologyAvailabilitySummary({ days: 1 }).data?.orgs ?? [];
  const setEnabled = useSetTopologyRuleEnabled();
  const remove = useDeleteTopologyRule();
  const busy = usePendingKeys<number>();
  const { confirm, alert } = useDialogs();
  // A rule reaches beyond inventory groups: an account limited to some may only read.
  const auth = useAuthStatus().data;
  const canWrite = canWriteFeature('monitoring', auth) && !auth?.object_scope?.restricted;
  const [form, setForm] = useState<{ id: number | null; values: RuleFormValues } | null>(null);

  function orgName(orgRef: number, provider: string): string {
    const names = orgs
      .filter((o) => o.org_ref === orgRef && (!provider || o.provider === provider))
      .map((o) => o.org_name || `${sourceTypeLabel(o.provider)} ${o.org_ref}`);
    return names.join(', ') || `Organization ${orgRef}`;
  }

  async function run(rule: ListedTopologyRule, action: () => Promise<unknown>) {
    await busy.run(rule.id, async () => {
      try {
        await action();
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  async function handleDelete(rule: ListedTopologyRule) {
    const what = ruleConditionLines(rule, orgName).join(', ');
    const ok = await confirm({
      title: 'Delete not monitored rule',
      message:
        `Delete the rule "${what}"? What it matches is monitored again; ` +
        'nothing is raised for what is already down.',
      confirmLabel: 'Delete',
    });
    if (ok) await run(rule, () => remove.mutateAsync(rule.id));
  }

  return (
    <div>
      <div className="toolbar" style={{ justifyContent: 'space-between' }}>
        <span className="text-muted">
          Rules that stop monitoring what integrations collect. To silence something for a while, mute it instead.
        </span>
        {canWrite && (
          <button type="button" className="btn btn-primary" onClick={() => setForm({ id: null, values: EMPTY_RULE_FORM })}>
            + New rule
          </button>
        )}
      </div>

      {rules.error && !rules.data ? (
        <QueryError what="not monitored rules" query={rules} />
      ) : !rules.data ? (
        <LoadingState />
      ) : !rules.data.rules.length ? (
        <EmptyState message="No rules: everything the integrations collect is monitored." />
      ) : (
        <DataTable>
          <thead>
            <tr>
              <th>Conditions</th>
              <th>Matches now</th>
              <th>Reason</th>
              <th>Added by</th>
              <th>Status</th>
              {canWrite && <th aria-label="Actions" />}
            </tr>
          </thead>
          <tbody>
            {rules.data.rules.map((r) => (
              <tr key={r.id}>
                <td>
                  {ruleConditionLines(r, orgName).map((line) => (
                    <div key={line}>{line}</div>
                  ))}
                </td>
                <td>
                  {r.enabled ? formatCount(r.match_count) : `Would match ${formatCount(r.match_count)}`}
                  {r.match_count > 0 && (
                    <div className="text-muted" style={{ fontSize: '0.8em' }}>
                      {matchedNames(r.match_names, r.match_count)}
                    </div>
                  )}
                </td>
                <td>{r.reason || '-'}</td>
                <td>
                  {r.created_by || '-'}
                  <div className="text-muted" style={{ fontSize: '0.8em' }}>{formatBackendDateTime(r.created_at)}</div>
                </td>
                <td>
                  <Badge size="sm" tone={r.enabled ? 'success' : undefined}>{r.enabled ? 'On' : 'Off'}</Badge>
                </td>
                {canWrite && (
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      onClick={() => setForm({ id: r.id, values: ruleFormValues(r) })}
                    >
                      Edit
                    </button>{' '}
                    <BusyButton
                      className="btn btn-sm btn-secondary"
                      busy={busy.isPending(r.id)}
                      onClick={() => void run(r, () => setEnabled.mutateAsync({ id: r.id, enabled: !r.enabled }))}
                    >
                      {r.enabled ? 'Turn off' : 'Turn on'}
                    </BusyButton>{' '}
                    <DeleteButton busy={busy.isPending(r.id)} onClick={() => void handleDelete(r)} />
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}

      {form && <TopologyRuleModal ruleId={form.id} initial={form.values} onClose={() => setForm(null)} />}
    </div>
  );
}
