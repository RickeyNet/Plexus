import { useMemo, useState } from 'react';

import { useCompareCommandRunHost, useCompareCommandRuns } from '@/api/commandRuns';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { SecretsMaskedNote } from '@/components/SecretsMaskedNote';
import { formatBackendDateTime } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';
import { UnifiedDiff } from '@/pages/Configuration/UnifiedDiff';

import { COMPARE_LABEL, compareByHost, runTitle, type HostComparison } from './commandRuns';

/** What changed between two runs, device by device. */
export function CommandRunCompare({ baseId, otherId, onBack }: { baseId: number; otherId: number; onBack: () => void }) {
  const query = useCompareCommandRuns(baseId, otherId);
  const [changedOnly, setChangedOnly] = useState(false);
  const [openHost, setOpenHost] = useState<HostComparison | null>(null);
  const data = query.data;
  const hosts = useMemo(() => compareByHost(data?.rows ?? []), [data]);
  const changed = hosts.filter((h) => h.changed > 0);
  const shown = changedOnly ? changed : hosts;

  return (
    <div className="stack">
      <div className="toolbar">
        <button type="button" className="btn btn-secondary" onClick={onBack}>Back to runs</button>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', cursor: 'pointer' }}>
          <input type="checkbox" checked={changedOnly} onChange={(e) => setChangedOnly(e.target.checked)} />
          Changed devices only
        </label>
      </div>
      {query.isError && !data ? (
        <QueryError what="the comparison" query={query} />
      ) : !data ? (
        <LoadingState />
      ) : (
        <>
          <div className="card card-sm">
            <div style={{ fontWeight: 600 }}>
              {changed.length === 0 ? 'No output changed' : `Output changed on ${countLabel(changed.length, 'device', 'devices')}`}
            </div>
            <div className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.25rem' }}>
              {`From ${runTitle(data.base)} (${formatBackendDateTime(data.base.created_at)}) to ${runTitle(data.other)} (${formatBackendDateTime(data.other.created_at)})`}
            </div>
          </div>
          {shown.length === 0 ? (
            <EmptyState message={changedOnly ? 'No device has a changed output' : 'The two runs have no results to compare'} />
          ) : (
            <DataTable>
              <thead>
                <tr><th>Device</th><th>Commands</th><th><span className="sr-only">Differences</span></th></tr>
              </thead>
              <tbody>
                {shown.map((host) => (
                  <tr key={host.hostId}>
                    <td><DeviceLink hostId={host.hostId} name={host.hostname} /></td>
                    <td>
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
                        {host.rows.map((row) => {
                          const label = COMPARE_LABEL[row.result];
                          return (
                            <div key={row.command} style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
                              <code>{row.command}</code>
                              <Badge tone={label.tone} size="sm" title={label.title}>{label.text}</Badge>
                            </div>
                          );
                        })}
                      </div>
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      {host.changed > 0 && (
                        <button type="button" className="btn btn-sm btn-secondary" onClick={() => setOpenHost(host)}>
                          View Differences
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </DataTable>
          )}
        </>
      )}
      {openHost && (
        <HostDiffModal baseId={baseId} otherId={otherId} host={openHost} onClose={() => setOpenHost(null)} />
      )}
    </div>
  );
}

function HostDiffModal({ baseId, otherId, host, onClose }: {
  baseId: number;
  otherId: number;
  host: HostComparison;
  onClose: () => void;
}) {
  const query = useCompareCommandRunHost(baseId, otherId, host.hostId);
  const data = query.data;
  return (
    <Modal isOpen onClose={onClose} title={`Differences on ${host.hostname}`} size="large">
      {query.isError && !data ? (
        <QueryError what="the differences" query={query} />
      ) : !data ? (
        <LoadingState />
      ) : (
        <>
          {data.secrets_masked && <SecretsMaskedNote />}
          {data.diffs.map((d) => (
            <section key={d.command} style={{ marginBottom: '1.25rem' }}>
              <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap', marginBottom: '0.35rem' }}>
                <code style={{ fontWeight: 600 }}>{d.command}</code>
                <span className="drift-diff-added">+{d.added}</span>
                <span className="drift-diff-removed">-{d.removed}</span>
              </div>
              <UnifiedDiff diffText={d.diff} />
            </section>
          ))}
        </>
      )}
    </Modal>
  );
}
