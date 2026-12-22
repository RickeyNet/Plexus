import { useState } from 'react';

import {
  useCommandCatalog,
  useCommandRun,
  useCommandRunOutput,
  type CommandOutput,
  type CommandRunHost,
} from '@/api/commandRuns';
import { Badge, StatusBadge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { CopyButton } from '@/components/CopyButton';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { SecretsMaskedNote } from '@/components/SecretsMaskedNote';
import { formatBackendDateTime } from '@/lib/datetime';

import { runCommands, runCounts, runTarget, runTitle } from './commandRuns';

/** One run: its devices, and the output of the one opened. */
export function CommandRunView({ runId, onBack }: { runId: number; onBack: () => void }) {
  const query = useCommandRun(runId);
  const catalog = useCommandCatalog().data;
  const [openHost, setOpenHost] = useState<CommandRunHost | null>(null);
  const run = query.data;

  return (
    <div className="stack">
      <div className="toolbar">
        <button type="button" className="btn btn-secondary" onClick={onBack}>Back to runs</button>
      </div>
      {query.isError && !run ? (
        <QueryError what="this run" query={query} />
      ) : !run ? (
        <LoadingState />
      ) : (
        <>
          <div className="card card-sm">
            <div style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
              {runTitle(run)} <StatusBadge status={run.status} size="sm" />
            </div>
            <div className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.25rem' }}>
              {runTarget(run)} • {formatBackendDateTime(run.created_at)} • by {run.created_by}
              {runCounts(run) && <> • {runCounts(run)}</>}
            </div>
            <div style={{ fontSize: '0.85rem', marginTop: '0.25rem' }}>{runCommands(run, catalog)}</div>
          </div>
          {run.status === 'interrupted' && (
            <Callout tone="warning">
              Plexus stopped before this run ended. The devices read until then are kept; run the commands again for the rest.
            </Callout>
          )}
          <DataTable>
            <thead>
              <tr><th>Device</th><th>Type</th><th>Status</th><th>Note</th><th><span className="sr-only">Output</span></th></tr>
            </thead>
            <tbody>
              {run.hosts.map((host) => (
                <tr key={host.id}>
                  <td><DeviceLink hostId={host.host_id} name={host.hostname} address={host.ip_address} /></td>
                  <td>{host.device_type || '-'}</td>
                  <td><StatusBadge status={host.status} size="sm" /></td>
                  <td>{host.error || (host.status === 'partial' ? 'Some commands gave no output' : '')}</td>
                  <td style={{ textAlign: 'right' }}>
                    {host.finished_at && (
                      <button type="button" className="btn btn-sm btn-secondary" onClick={() => setOpenHost(host)}>
                        View Output
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        </>
      )}
      {openHost && <HostOutputModal runId={runId} host={openHost} onClose={() => setOpenHost(null)} />}
    </div>
  );
}

/** What one device of a run answered, command by command. */
export function HostOutputModal({
  runId,
  host,
  onClose,
}: {
  runId: number;
  host: Pick<CommandRunHost, 'id' | 'hostname' | 'ip_address'>;
  onClose: () => void;
}) {
  const query = useCommandRunOutput(runId, host.id);
  const data = query.data;
  return (
    <Modal isOpen onClose={onClose} title={`Output of ${host.hostname || host.ip_address}`} size="large">
      {query.isError && !data ? (
        <QueryError what="the output" query={query} />
      ) : !data ? (
        <LoadingState />
      ) : (
        <>
          {data.error && <Callout tone="danger">{data.error}</Callout>}
          {data.secrets_masked && <SecretsMaskedNote />}
          {data.outputs.map((output) => <OutputBlock key={output.command} output={output} />)}
        </>
      )}
    </Modal>
  );
}

export function OutputBlock({ output }: { output: CommandOutput }) {
  return (
    <section style={{ marginBottom: '1.25rem' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap', marginBottom: '0.35rem' }}>
        <code style={{ fontWeight: 600 }}>{output.command}</code>
        {output.status === 'failed' && <Badge tone="danger" size="sm">Failed</Badge>}
        {output.status === 'not_allowed' && <Badge size="sm">Not sent</Badge>}
        {output.output && <CopyButton text={output.output} />}
      </div>
      {output.error && <div className="text-muted" style={{ fontSize: '0.85rem' }}>{output.error}</div>}
      {output.truncated && (
        <div className="text-muted" style={{ fontSize: '0.85rem' }}>Very long output: only the first part is kept.</div>
      )}
      {output.output ? (
        <pre className="drift-diff-viewer">{output.output}</pre>
      ) : (
        output.status === 'ok' && <div className="text-muted" style={{ fontSize: '0.85rem' }}>The device printed nothing.</div>
      )}
    </section>
  );
}
