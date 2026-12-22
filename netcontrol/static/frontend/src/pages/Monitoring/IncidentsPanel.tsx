// Monitoring > Alerts, above the alert list: the incidents, each the alerts
// of one event (a down root cause and the devices behind it, or one site in a
// time window) on one line, with how many are open. Open shows the open ones,
// Resolved the closed ones. Renders nothing while there is no incident at
// all, so a quiet network keeps the page short.
import { useState } from 'react';
import { Link } from 'react-router';

import { MONITORING_PAGE_SIZE, useMonitoringIncidents } from '@/api/monitoring';
import { Badge, SeverityBadge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { Pager } from '@/components/Pager';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';

import { incidentCounts, incidentLink, incidentState } from './incidents';

export function IncidentsPanel() {
  const [view, setView] = useState<'open' | 'resolved'>('open');
  const [offset, setOffset] = useState(0);
  const incidents = useMonitoringIncidents({ state: view, offset, limit: MONITORING_PAGE_SIZE });
  const data = incidents.data;

  if (incidents.isError && !data) return <QueryError what="the incidents" query={incidents} />;
  // No incident ever (or none kept): nothing to show.
  if (!data || (data.all ?? data.total) === 0) return null;

  function show(next: 'open' | 'resolved') {
    setView(next);
    setOffset(0);
  }

  return (
    <section className="card card-sm" aria-label="Incidents">
      <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)', flexWrap: 'wrap' }}>
        <strong>Incidents</strong>
        <Badge tone={data.open > 0 ? 'warning' : 'neutral'} size="sm">
          {countLabel(data.open, 'open', 'open')}
        </Badge>
        <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
          Alerts of one event (a device down and those behind it, or one site at one time) on one line.
        </span>
        <div style={{ marginLeft: 'auto', display: 'flex', gap: 'var(--space-1)' }}>
          <button
            type="button"
            className={`btn btn-sm ${view === 'open' ? 'btn-secondary' : 'btn-ghost'}`}
            aria-pressed={view === 'open'}
            onClick={() => show('open')}
          >
            Open
          </button>
          <button
            type="button"
            className={`btn btn-sm ${view === 'resolved' ? 'btn-secondary' : 'btn-ghost'}`}
            aria-pressed={view === 'resolved'}
            onClick={() => show('resolved')}
          >
            Resolved
          </button>
        </div>
      </div>
      {data.incidents.length === 0 ? (
        <EmptyState compact message={view === 'open' ? 'No open incidents.' : 'No resolved incidents.'} />
      ) : (
        <ul style={{ listStyle: 'none', margin: 'var(--space-2) 0 0', padding: 0 }}>
          {data.incidents.map((incident) => {
            const state = incidentState(incident);
            return (
              <li
                key={incident.id}
                style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)', flexWrap: 'wrap', padding: '0.25rem 0' }}
              >
                <SeverityBadge severity={incident.severity} size="sm" />
                <Badge tone={state.tone} size="sm">
                  {state.label}
                </Badge>
                <Link to={incidentLink(incident.id)} style={{ fontWeight: 600 }}>
                  {incident.title || `Incident ${incident.id}`}
                </Link>
                <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
                  {incidentCounts(incident)} · since {formatBackendDateTime(incident.opened_at)}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      <Pager offset={offset} pageSize={MONITORING_PAGE_SIZE} total={data.total} onChange={setOffset} />
    </section>
  );
}
