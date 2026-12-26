import { useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useRunbooks, type Runbook } from '@/api/diagnosis';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { deviceTypeName } from '@/lib/deviceTypes';
import { canWriteFeature } from '@/lib/tabGating';

import { RunbookAlertsModal } from './RunbookAlertsModal';
import { RunbookEditor } from './RunbookEditor';

export function RunbooksTab() {
  const { data: auth } = useAuthStatus();
  const query = useRunbooks();
  const canWrite = canWriteFeature('jobs', auth);
  // The runbook as it was when opened: a later refetch leaves the draft alone,
  // and its version lets the server refuse a save over someone else's.
  const [open, setOpen] = useState<{ runbook: Runbook | null; copyOf?: Runbook } | null>(null);

  const [alertsOf, setAlertsOf] = useState<Runbook | null>(null);

  return (
    <div>
      {canWrite && (
        <div className="toolbar">
          <span className="toolbar-spacer" />
          <button type="button" className="btn btn-primary" onClick={() => setOpen({ runbook: null })}>+ New Runbook</button>
        </div>
      )}

      {query.error && !query.data ? <QueryError what="runbooks" query={query} /> : query.isPending && <LoadingState />}
      {query.data && (query.data.length === 0 ? (
        <EmptyState
          message="No diagnosis runbooks"
          description={canWrite ? 'Add one to list the steps that find the cause of a problem on a device.' : undefined}
        />
      ) : (
        <DataTable aria-label="Diagnosis runbooks">
          <thead>
            <tr>
              <th>Runbook</th>
              <th>Device types</th>
              <th>Steps</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {query.data.map((r) => {
              const action = canWrite && !r.built_in ? 'Edit' : 'View';
              return (
                <tr key={r.id}>
                  <td>
                    <strong>{r.name}</strong>
                    {r.built_in && <> <Badge tone="neutral">Built in</Badge></>}
                    {r.description && <div className="text-muted" style={{ fontSize: '0.8em' }}>{r.description}</div>}
                  </td>
                  <td>{r.device_types.map(deviceTypeName).join(', ')}</td>
                  <td>{r.steps.length}</td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    {canWrite && r.built_in && (
                      <>
                        <button
                          type="button"
                          className="btn btn-sm btn-secondary"
                          onClick={() => setOpen({ runbook: null, copyOf: r })}
                          aria-label={`Copy ${r.name}`}
                        >
                          Copy
                        </button>{' '}
                        <button
                          type="button"
                          className="btn btn-sm btn-secondary"
                          onClick={() => setAlertsOf(r)}
                          aria-label={`Set alerts for ${r.name}`}
                        >
                          Set Alerts
                        </button>{' '}
                      </>
                    )}
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      onClick={() => setOpen({ runbook: r })}
                      aria-label={`${action} ${r.name}`}
                    >
                      {action}
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </DataTable>
      ))}

      {alertsOf && <RunbookAlertsModal runbook={alertsOf} onClose={() => setAlertsOf(null)} />}

      {open && (
        <RunbookEditor
          key={open.runbook?.id ?? 'new'}
          runbook={open.runbook}
          copyOf={open.copyOf}
          readOnly={!canWrite || !!open.runbook?.built_in}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  );
}
