// "Show commands" of the alert page: the read-only commands that collect the
// evidence of this alert on its device, run on request or by Plexus when the
// alert was raised, and the output kept with the alert.
import { useId, useState } from 'react';

import { type AlertCommandRun, useAlertCommands, useRunAlertCommands } from '@/api/commandRuns';
import { StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { HostOutputModal } from '@/pages/Jobs/CommandRunView';
import { RunCredentialField } from '@/pages/Jobs/RunCredentialField';

const isGoing = (run: AlertCommandRun) => run.status === 'queued' || run.status === 'running';

export function AlertCommands({
  alertId,
  deviceName,
  canRun,
}: {
  alertId: number;
  deviceName: string;
  canRun: boolean;
}) {
  const query = useAlertCommands(alertId);
  const [open, setOpen] = useState<AlertCommandRun | null>(null);
  const data = query.data;

  return (
    <section className="card" aria-label="Show commands">
      <h3 style={{ marginBottom: '0.5rem' }}>Show commands</h3>
      {query.isError && !data ? (
        <QueryError what="the show commands of this alert" query={query} />
      ) : !data ? (
        <LoadingState />
      ) : (
        <div className="stack stack-sm">
          {data.commands.length > 0 ? (
            <p style={{ margin: 0 }}>
              Read from this device, without changing it:{' '}
              {data.commands.map((command, i) => (
                <span key={command}>
                  {i > 0 && ', '}
                  <code>{command}</code>
                </span>
              ))}
            </p>
          ) : (
            <p className="text-muted" style={{ margin: 0 }}>{data.reason}.</p>
          )}
          {canRun && data.commands.length > 0 && <RunForm alertId={alertId} going={data.runs.some(isGoing)} />}
          {data.runs.length > 0 ? (
            <DataTable>
              <thead>
                <tr><th>Run</th><th>By</th><th>Status</th><th>Note</th><th><span className="sr-only">Output</span></th></tr>
              </thead>
              <tbody>
                {data.runs.map((run) => (
                  <tr key={run.id}>
                    <td>{formatBackendDateTime(run.created_at)}</td>
                    <td>{run.created_by || 'Plexus, when raised'}</td>
                    <td><StatusBadge status={run.status} size="sm" /></td>
                    <td>{run.error || (run.status === 'partial' ? 'Some commands gave no output' : '')}</td>
                    <td style={{ textAlign: 'right' }}>
                      {run.finished_at && run.status !== 'skipped' && (
                        <button
                          type="button"
                          className="btn btn-sm btn-secondary"
                          aria-label={`View output of ${formatBackendDateTime(run.created_at)}`}
                          onClick={() => setOpen(run)}
                        >
                          View Output
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </DataTable>
          ) : (
            data.commands.length > 0 && <EmptyState compact message="Not run for this alert yet." />
          )}
        </div>
      )}
      {open && (
        <HostOutputModal
          runId={open.id}
          host={{ id: open.run_host_id, hostname: deviceName, ip_address: '' }}
          onClose={() => setOpen(null)}
        />
      )}
    </section>
  );
}

/** Mounted only for a user who may run commands: it reads their credentials. */
function RunForm({ alertId, going }: { alertId: number; going: boolean }) {
  const fid = useId();
  const run = useRunAlertCommands(alertId);
  const [credentialId, setCredentialId] = useState('');
  return (
    <>
      {run.error && <Callout tone="danger">{(run.error as Error).message}</Callout>}
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', gap: 'var(--space-3)' }}>
        <RunCredentialField id={`${fid}-credential`} value={credentialId} onChange={setCredentialId} />
        <BusyButton
          className="btn btn-primary form-group"
          busy={run.isPending || going}
          busyLabel="Running…"
          onClick={() => run.mutate(credentialId ? Number(credentialId) : null)}
        >
          Run Show Commands
        </BusyButton>
      </div>
    </>
  );
}
