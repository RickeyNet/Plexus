import { useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import {
  type MonitoringKindRule,
  useDeleteMonitoringKindRule,
  useMonitoringKindRules,
  useSetMonitoringKindRuleEnabled,
} from '@/api/monitoringKinds';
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
import { usePendingKeys } from '@/lib/usePendingKeys';

import { KindRuleModal } from './KindRuleModal';
import { canChangeKinds, kindLabel } from './monitoringKinds';

/** The kinds of inventory device that are not monitored, under Configure > Not monitored. */
export function KindRules() {
  const rules = useMonitoringKindRules();
  const setEnabled = useSetMonitoringKindRuleEnabled();
  const remove = useDeleteMonitoringKindRule();
  const busy = usePendingKeys<number>();
  const { confirm, alert } = useDialogs();
  const canWrite = canChangeKinds(useAuthStatus().data);
  const [adding, setAdding] = useState(false);

  async function run(rule: MonitoringKindRule, action: () => Promise<unknown>) {
    await busy.run(rule.id, async () => {
      try {
        await action();
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  async function handleDelete(rule: MonitoringKindRule) {
    const ok = await confirm({
      title: 'Delete choice',
      message: `Delete "${kindLabel(rule)}"? Its devices are monitored again, as their own or group's mode says.`,
      confirmLabel: 'Delete',
    });
    if (ok) await run(rule, () => remove.mutateAsync(rule.id));
  }

  return (
    <section>
      <div className="toolbar" style={{ justifyContent: 'space-between' }}>
        <span className="text-muted">Kinds of inventory device that are not monitored, including ones added later.</span>
        {canWrite && (
          <button type="button" className="btn btn-primary" onClick={() => setAdding(true)}>
            + Device kind
          </button>
        )}
      </div>

      {rules.error && !rules.data ? (
        <QueryError what="device kinds" query={rules} />
      ) : !rules.data ? (
        <LoadingState />
      ) : !rules.data.rules.length ? (
        <EmptyState message="No kind of inventory device is left out." />
      ) : (
        <DataTable>
          <thead>
            <tr>
              <th>Kind</th>
              <th>Devices</th>
              <th>Added by</th>
              <th>Status</th>
              {canWrite && <th aria-label="Actions" />}
            </tr>
          </thead>
          <tbody>
            {rules.data.rules.map((r) => (
              <tr key={r.id}>
                <td>{kindLabel(r)}</td>
                <td>{r.enabled ? formatCount(r.match_count) : `Would match ${formatCount(r.match_count)}`}</td>
                <td>
                  {r.created_by || '-'}
                  <div className="text-muted" style={{ fontSize: '0.8em' }}>{formatBackendDateTime(r.created_at)}</div>
                </td>
                <td>
                  <Badge size="sm" tone={r.enabled ? 'success' : undefined}>{r.enabled ? 'On' : 'Off'}</Badge>
                </td>
                {canWrite && (
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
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

      {adding && <KindRuleModal onClose={() => setAdding(false)} />}
    </section>
  );
}
