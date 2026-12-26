// What changed on the problem map's devices before the first alert, newest
// first, each linked to its page. The server sends only the kinds the user may
// read.
import { Link } from 'react-router';

import type { ProblemChange, ProblemTopology } from '@/api/monitoring';
import { formatBackendDateTime } from '@/lib/datetime';

const PAGE: Record<ProblemChange['kind'], (id: number) => string> = {
  config: (id) => `/configuration/drift?event=${id}`,
  deployment: (id) => `/change-management/deployments?deployment=${id}`,
  upgrade: (id) => `/software/upgrades?campaign=${id}`,
  topology: (id) => `/topology?changes=${id}`,
};

export function ProblemChanges({ data }: { data: ProblemTopology }) {
  const changes = data.changes ?? [];
  return (
    <section aria-label="Recent changes">
      <h4 style={{ margin: '0 0 var(--space-2)' }}>Changed in the {data.changes_hours} hours before</h4>
      {changes.length === 0 ? (
        <p className="text-muted" style={{ margin: 0 }}>No changes are recorded on these devices.</p>
      ) : (
        <ul style={{ listStyle: 'none', margin: 0, padding: 0, maxHeight: 420, overflowY: 'auto' }}>
          {changes.map((change) => (
            <li key={`${change.kind}-${change.id}`} style={{ marginBottom: 'var(--space-2)', overflowWrap: 'anywhere' }}>
              <Link to={PAGE[change.kind](change.id)}>{change.title}</Link>
              <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
                {[formatBackendDateTime(change.at), change.devices.join(', '), change.status.replaceAll('_', ' ')]
                  .filter(Boolean)
                  .join(' · ')}
              </div>
            </li>
          ))}
        </ul>
      )}
      {data.changes_total > changes.length && (
        <p className="text-muted" style={{ margin: 0, fontSize: 'var(--text-sm)' }}>
          Showing the newest {changes.length} of {data.changes_total} changes.
        </p>
      )}
    </section>
  );
}
