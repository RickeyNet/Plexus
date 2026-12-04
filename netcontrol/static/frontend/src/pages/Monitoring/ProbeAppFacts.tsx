import type { ProbeAppFacts } from '@/api/serviceMonitoring';
import { formatBackendDateTime } from '@/lib/datetime';

import { pendingUpdates, probeAppInfo } from './probes';

/** One line for a list: the application's version and an "update" badge when it reports one. */
export function AppVersionLine({ app }: { app: ProbeAppFacts | null | undefined }) {
  if (!app) return null;
  const updates = pendingUpdates(app);
  return (
    <div style={{ fontSize: 'var(--text-sm)', marginTop: 'var(--space-1)' }}>
      <span>{probeAppInfo(app.app).label} {app.version || '?'}</span>
      {updates.length > 0 && (
        <span
          className="badge badge-warning"
          style={{ marginLeft: 'var(--space-2)' }}
          title={updates.map((c) => `${c.label}: ${c.installed || '?'} → ${c.latest || '?'}`).join('\n')}
        >
          update available
        </span>
      )}
    </div>
  );
}

/** What an application reported: its components (installed / latest), health facts and read warnings. */
export function AppFactsPanel({ app }: { app: ProbeAppFacts }) {
  return (
    <div className="stack stack-sm">
      {app.components.length > 0 && (
        <table className="data-table" aria-label="Application versions">
          <thead>
            <tr><th>Component</th><th>Installed</th><th>Latest</th><th>Update</th></tr>
          </thead>
          <tbody>
            {app.components.map((c) => (
              <tr key={c.key}>
                <td>{c.label}</td>
                <td>{c.installed || '-'}</td>
                <td>{c.latest || <span className="text-muted">not reported</span>}</td>
                <td>
                  {c.update_available === true ? (
                    <span className="badge badge-warning">available</span>
                  ) : c.update_available === false ? (
                    <span className="badge badge-success">{c.skipped ? `up to date (${c.skipped} skipped)` : 'up to date'}</span>
                  ) : (
                    <span className="text-muted">not reported</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {app.facts.length > 0 && (
        <dl style={{ display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: 'var(--space-1) var(--space-4)', margin: 0 }}>
          {app.facts.map((f) => (
            <div key={f.label} style={{ display: 'contents' }}>
              <dt className="text-muted">{f.label}</dt>
              <dd style={{ margin: 0 }}>{f.value}</dd>
            </div>
          ))}
        </dl>
      )}
      {app.warnings.length > 0 && (
        <ul className="text-muted" style={{ margin: 0, paddingLeft: 'var(--space-4)', fontSize: 'var(--text-sm)' }}>
          {app.warnings.map((w) => <li key={w}>{w}</li>)}
        </ul>
      )}
      {app.checked_at && (
        <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
          Read {formatBackendDateTime(app.checked_at)}
        </div>
      )}
    </div>
  );
}
