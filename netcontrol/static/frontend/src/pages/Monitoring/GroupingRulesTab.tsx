import { useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import {
  useDeleteGroupingRule,
  useEnableGroupingRule,
  useGroupingRules,
  type GroupingRule,
} from '@/api/groupingRules';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { GroupingRuleModal } from './GroupingRuleModal';
import { GROUPING_RELATIONS } from './groupingRules';
import { INACTIVE_OPACITY } from './helpers';

// Monitoring -> Configure -> Rules, Kind Grouping rules: which two alerts the
// user wants in one incident (docs/monitoring.md#correlation-rules).
export function GroupingRulesTab() {
  const rules = useGroupingRules();
  const enable = useEnableGroupingRule();
  const del = useDeleteGroupingRule();
  const { confirm, alert } = useDialogs();
  const toggling = usePendingKeys<number>();
  const deleting = usePendingKeys<number>();
  // Write controls only for a user who may use them (the server refuses the
  // rest): a rule applies to every device, so a user limited to some cannot.
  const auth = useAuthStatus().data;
  const canWrite = canWriteFeature('monitoring', auth) && !auth?.object_scope?.restricted;
  const [editing, setEditing] = useState<GroupingRule | 'new' | null>(null);

  async function attempt(action: () => Promise<unknown>) {
    try {
      await action();
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }

  async function remove(rule: GroupingRule) {
    const ok = await confirm({
      title: 'Delete grouping rule',
      message: `Delete rule '${rule.title}'? Incidents it made keep their alerts and title.`,
      confirmLabel: 'Delete',
    });
    if (ok) await deleting.run(rule.id, () => attempt(() => del.mutateAsync(rule.id)));
  }

  return (
    <div>
      <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.5rem' }}>
        <span className="text-muted" style={{ fontSize: '0.85em' }}>
          Each rule puts two alerts raised close together into one incident. Rules are tried from the top.
        </span>
        {canWrite && <button className="btn btn-primary" onClick={() => setEditing('new')}>+ New Grouping Rule</button>}
      </div>

      {rules.error && !rules.data ? <QueryError what="grouping rules" query={rules} /> : rules.isPending && <LoadingState />}
      {rules.data && (rules.data.length === 0 ? (
        <EmptyState message="No grouping rules" description="Without rules, alerts are grouped by down root cause and by site." />
      ) : (
        <DataTable aria-label="Grouping rules">
          <thead>
            <tr>
              <th>Incident title</th>
              <th>Alerts</th>
              <th>Raised</th>
              <th>Within</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {rules.data.map((r) => (
              <tr key={r.id}>
                <td style={{ opacity: r.enabled ? 1 : INACTIVE_OPACITY }}>
                  <strong>{r.title}</strong>
                  {!r.enabled && <span className="text-muted" style={{ fontSize: '0.75em', marginLeft: '0.3rem' }}>(off)</span>}
                </td>
                <td>{r.alert_a} and {r.alert_b}</td>
                <td>{GROUPING_RELATIONS.find((o) => o.value === r.relation)?.label ?? r.relation}</td>
                <td style={{ whiteSpace: 'nowrap' }}>{r.window_minutes} min</td>
                <td>
                  {canWrite && (
                    <div style={{ display: 'flex', gap: '0.4rem', justifyContent: 'flex-end' }}>
                      <button className="btn btn-sm btn-secondary" onClick={() => setEditing(r)} aria-label={`Edit ${r.title}`}>Edit</button>
                      <BusyButton
                        className="btn btn-sm btn-secondary"
                        style={{ whiteSpace: 'nowrap' }}
                        busy={toggling.isPending(r.id)}
                        onClick={() => void toggling.run(r.id, () => attempt(() => enable.mutateAsync({ id: r.id, enabled: !r.enabled })))}
                      >
                        {r.enabled ? 'Turn off' : 'Turn on'}
                      </BusyButton>
                      <DeleteButton busy={deleting.isPending(r.id)} onClick={() => void remove(r)} />
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      ))}

      {editing && (
        <GroupingRuleModal
          key={editing === 'new' ? 'new' : editing.id}
          rule={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
        />
      )}
    </div>
  );
}
