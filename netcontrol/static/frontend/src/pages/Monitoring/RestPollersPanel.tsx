import { useId, useState } from 'react';

import { useHostOptions } from '@/api/inventory';
import {
  useDeleteRestPoller,
  useRestPollers,
  useTestRestPoller,
  type RestPoller,
  type RestPollerTestResult,
} from '@/api/restPollers';
import { Callout } from '@/components/Callout';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { RestPollerModal } from './RestPollerModal';
import { restPollerSummary } from './restPollers';

/** REST pollers: JSON endpoint values as custom metrics. Shown in the OID
 *  Profiles sub-tab; writes and the test fetch are admin-only. */
export function RestPollersPanel({ isAdmin }: { isAdmin: boolean }) {
  const { confirm, alert } = useDialogs();
  const query = useRestPollers();
  const del = useDeleteRestPoller();
  const deleting = usePendingKeys<number>();
  const [editing, setEditing] = useState<{ poller: RestPoller | null; key: number } | null>(null);
  const [testing, setTesting] = useState<number | null>(null);
  const pollers = query.data?.pollers ?? [];

  async function handleDelete(p: RestPoller) {
    if (!(await confirm({ title: 'Delete REST poller', message: `Delete REST poller "${p.name}"?`, confirmLabel: 'Delete' }))) return;
    await deleting.run(p.id, async () => {
      try {
        await del.mutateAsync(p.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  return (
    <div className="card">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <h4 style={{ margin: 0 }}>REST pollers</h4>
        {isAdmin && (
          <button className="btn btn-primary btn-sm" onClick={() => setEditing({ poller: null, key: Date.now() })}>
            + New REST poller
          </button>
        )}
      </div>
      <p className="text-muted" style={{ margin: '0.5rem 0 0.75rem' }}>
        A REST poller fetches a JSON endpoint at each poll of the devices it is assigned to and stores the value at each
        path as the metric custom_&lt;metric_name&gt;, as an OID profile&apos;s, for charts, baselines and alert rules.
        Devices on a remote poller are not read.
      </p>
      {query.error && !query.data ? (
        <QueryError what="REST pollers" query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : pollers.length === 0 ? (
        <div className="empty-state">
          {isAdmin ? 'No REST pollers. Click "+ New REST poller" to read a JSON endpoint.' : 'No REST pollers.'}
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {pollers.map((p) => (
            <div key={p.id} style={{ borderTop: '1px solid var(--border)', paddingTop: '0.5rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem' }}>
                <div style={{ minWidth: 0 }}>
                  <strong>{p.name}</strong>
                  {!p.enabled && <span className="badge badge-secondary" style={{ marginLeft: '0.5rem' }}>disabled</span>}
                  {p.last_status && (
                    <span
                      className={`badge ${p.last_status.ok ? 'badge-success' : 'badge-danger'}`}
                      style={{ marginLeft: '0.5rem' }}
                      title={p.last_status.error || undefined}
                    >
                      {p.last_status.ok ? 'last fetch ok' : 'last fetch failed'}
                    </span>
                  )}
                  <div className="text-muted" style={{ fontSize: '0.85em', overflowWrap: 'anywhere' }}>
                    <code>{p.url}</code> · {restPollerSummary(p)}
                    {p.has_secret ? ` · secret in ${p.auth_header}` : ''}
                  </div>
                  {p.last_status && !p.last_status.ok && (
                    <div className="text-muted" style={{ fontSize: '0.85em' }}>{p.last_status.error}</div>
                  )}
                </div>
                {isAdmin && (
                  <div style={{ display: 'flex', gap: '0.5rem', flexShrink: 0 }}>
                    <button className="btn btn-sm btn-secondary" onClick={() => setTesting(testing === p.id ? null : p.id)}>
                      Test
                    </button>
                    <button className="btn btn-sm btn-secondary" onClick={() => setEditing({ poller: p, key: Date.now() })}>
                      Edit
                    </button>
                    <DeleteButton busy={deleting.isPending(p.id)} onClick={() => void handleDelete(p)} />
                  </div>
                )}
              </div>
              {testing === p.id && <RestPollerTest poller={p} />}
            </div>
          ))}
        </div>
      )}
      {editing && (
        <RestPollerModal key={editing.key} poller={editing.poller} isOpen onClose={() => setEditing(null)} />
      )}
    </div>
  );
}

function RestPollerTest({ poller }: { poller: RestPoller }) {
  const fid = useId();
  const hosts = useHostOptions(true);
  const test = useTestRestPoller();
  const [hostId, setHostId] = useState<number | null>(poller.host_ids[0] ?? null);
  const result: RestPollerTestResult | undefined = test.data;

  return (
    <div style={{ marginTop: '0.5rem' }}>
      <div className="toolbar" style={{ alignItems: 'flex-end' }}>
        <div className="form-group" style={{ marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-host`}>Device</label>
          <select
            id={`${fid}-host`}
            className="form-select"
            value={hostId ?? ''}
            onChange={(e) => setHostId(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">Pick a device</option>
            {(hosts.data ?? []).map((h) => <option key={h.id} value={h.id}>{h.hostname} ({h.ip_address})</option>)}
          </select>
        </div>
        <button
          className="btn btn-sm btn-primary"
          disabled={hostId == null || test.isPending}
          onClick={() => hostId != null && test.mutate({ id: poller.id, hostId })}
        >
          {test.isPending ? 'Fetching…' : 'Fetch once'}
        </button>
      </div>
      {test.error && <Callout tone="danger">{(test.error as Error).message}</Callout>}
      {result && !result.ok && <Callout tone="danger">{result.error || 'The fetch failed'}</Callout>}
      {result && result.ok && (
        <>
          <p className="text-muted" style={{ fontSize: '0.85em', margin: '0.5rem 0' }}>
            <code>{result.url}</code> answered HTTP {result.status}. Nothing is stored; a counter shows its count, not a rate.
            {result.missing && result.missing.length > 0 && ` No value at the path of: ${result.missing.join(', ')}.`}
          </p>
          <table className="data-table">
            <thead><tr><th>Metric</th><th>Row</th><th>Value</th></tr></thead>
            <tbody>
              {result.values.map(([metric, row, num, text]) => (
                <tr key={`${metric}|${row}`}>
                  <td><code>{metric}</code></td>
                  <td>{row}</td>
                  <td>{num != null ? num : text}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}
