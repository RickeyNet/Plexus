import { useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import {
  useDeleteReportDefinition,
  useReportDefinitions,
  useUpdateReportDefinition,
  type ReportDefinition,
} from '@/api/reports';
import { StatusBadge } from '@/components/Badge';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';

import { isScheduleOn, reportTypeLabel, scheduleLabel } from './helpers';
import { ScheduleFormModal } from './ScheduleFormModal';

export function SchedulesTab() {
  const auth = useAuthStatus().data;
  const { confirm, alert } = useDialogs();
  const query = useReportDefinitions();
  const updateMut = useUpdateReportDefinition();
  const deleteMut = useDeleteReportDefinition();
  const [editing, setEditing] = useState<ReportDefinition | 'new' | null>(null);

  if (query.isError && !query.data) return <QueryError what="scheduled reports" query={query} />;
  if (query.isPending) return <LoadingState />;
  const defs = query.data?.reports ?? [];

  // The server lets the user who saved a schedule, or an admin, change it.
  const canChange = (d: ReportDefinition) => auth?.role === 'admin' || (!!d.created_by && d.created_by === auth?.username);
  const fail = (e: unknown) => void alert({ message: (e as Error).message, variant: 'error' });

  function toggle(d: ReportDefinition) {
    updateMut.mutate(
      {
        id: d.id,
        data: { name: d.name, parameters_json: d.parameters_json, schedule: isScheduleOn(d.schedule) ? 'off' : '@daily' },
      },
      { onError: fail },
    );
  }

  async function remove(d: ReportDefinition) {
    if (!(await confirm({
      title: 'Delete scheduled report',
      message: `Delete scheduled report "${d.name}"? Runs it already made stay in History.`,
      confirmLabel: 'Delete',
    }))) return;
    deleteMut.mutate(d.id, { onError: fail });
  }

  return (
    <div>
      <div className="toolbar">
        <span className="toolbar-spacer" />
        <button type="button" className="btn btn-primary" onClick={() => setEditing('new')}>New Schedule</button>
      </div>
      {defs.length === 0 ? (
        <div className="card-inset">
          <EmptyState compact message="No scheduled reports. Choose New Schedule to run a report on its own." />
        </div>
      ) : (
        <table className="data-table">
          <thead>
            <tr><th>Name</th><th>Type</th><th>Runs</th><th>Last run</th><th>Saved by</th><th>Actions</th></tr>
          </thead>
          <tbody>
            {defs.map((d) => (
              <tr key={d.id}>
                <td>{d.name}</td>
                <td>{reportTypeLabel(d.report_type)}</td>
                <td>
                  <StatusBadge status={isScheduleOn(d.schedule) ? 'enabled' : 'disabled'} />{' '}
                  {scheduleLabel(d.schedule)}
                </td>
                <td>{d.last_run_at ? formatBackendDateTime(d.last_run_at) : 'Never'}</td>
                <td>{d.created_by || '-'}</td>
                <td style={{ display: 'flex', gap: '0.35rem' }}>
                  {canChange(d) && (
                    <>
                      <button type="button" className="btn btn-sm btn-secondary" onClick={() => setEditing(d)}>Edit</button>
                      <button type="button" className="btn btn-sm btn-secondary" disabled={updateMut.isPending} onClick={() => toggle(d)}>
                        {isScheduleOn(d.schedule) ? 'Disable' : 'Enable'}
                      </button>
                      <DeleteButton onClick={() => void remove(d)} />
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {editing && (
        <ScheduleFormModal
          key={editing === 'new' ? 'new' : editing.id}
          definition={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
        />
      )}
    </div>
  );
}
