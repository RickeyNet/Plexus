// Monitoring > Alerts > one incident (/monitoring/incidents/:incidentId): the
// alerts of one event grouped into one incident (GET
// /api/monitoring/incidents/{id}): what grouped them (the down root cause, or
// the site and time window), its state, severity and counts, and every alert
// in it, newest first, each linked to its own page, and Path Mode from the
// root cause device (AlertPathMode.tsx). An id that is not a number, unknown
// or with no alert in the caller's scope shows a not-found state.
import type { ReactNode } from 'react';
import { Link, useParams } from 'react-router';

import { ApiError } from '@/api/client';
import { type MonitoringIncidentDetail, useMonitoringIncident } from '@/api/monitoring';
import { Badge, SeverityBadge } from '@/components/Badge';
import { DefinitionList } from '@/components/DefinitionList';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { PageHeader } from '@/components/PageHeader';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { alertSubjectName, reasonLine } from '@/lib/healthReason';
import { severityTone, toneColor } from '@/lib/severity';

import { IncidentPathMode } from './AlertPathMode';
import { ALERT_SOURCES, alertDetailLink, alertState, parseAlertId } from './helpers';
import { incidentCause, incidentCounts, incidentState } from './incidents';
import { ProblemMap } from './ProblemMap';

const SECTION_HEADING = { marginBottom: '0.5rem' } as const;

export function IncidentDetail() {
  const { incidentId: param } = useParams<{ incidentId: string }>();
  const incidentId = parseAlertId(param);
  const query = useMonitoringIncident(incidentId);

  if (incidentId == null) return <IncidentNotFound />;
  if (query.isError && !query.data) {
    if (query.error instanceof ApiError && query.error.status === 404) return <IncidentNotFound />;
    return (
      <div className="stack">
        <PageHeader title="Incident" />
        <QueryError what="the incident" query={query} />
      </div>
    );
  }
  if (!query.data) {
    return (
      <div className="stack">
        <PageHeader title="Incident" />
        <LoadingState text="Loading the incident…" />
      </div>
    );
  }
  return <IncidentBody detail={query.data} />;
}

function IncidentNotFound() {
  return (
    <div className="stack">
      <PageHeader title="Incident not found" />
      <EmptyState
        message="This incident does not exist, or it is not visible to you."
        description="Resolved incidents are removed by retention after a while, and an incident of devices outside your inventory groups is not shown."
        action={
          <Link className="btn btn-secondary" to="/monitoring/alerts">
            Back to Alerts
          </Link>
        }
      />
    </div>
  );
}

function IncidentBody({ detail }: { detail: MonitoringIncidentDetail }) {
  const { incident, alerts } = detail;
  const state = incidentState(incident);
  const rows: [string, ReactNode][] = [
    ['What grouped it', incidentCause(incident)],
    [
      'Root cause',
      incident.root_host_id != null ? (
        <DeviceLink hostId={incident.root_host_id} name={incident.root_hostname || `device ${incident.root_host_id}`} />
      ) : (
        'None known'
      ),
    ],
    ['Site', incident.site_name || 'None'],
    ['Opened', formatBackendDateTime(incident.opened_at)],
    ['Newest alert', formatBackendDateTime(incident.last_alert_at)],
    ['Resolved', incident.resolved_at ? formatBackendDateTime(incident.resolved_at) : 'Not yet'],
    ['Alerts', incidentCounts(incident)],
  ];

  return (
    <div className="stack">
      <PageHeader title={incident.title || `Incident ${incident.id}`}>
        <Link className="btn btn-sm btn-secondary" to="/monitoring/alerts">
          All alerts
        </Link>
      </PageHeader>

      <section className="card" aria-label="Incident summary">
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 'var(--space-2)' }}>
          <SeverityBadge severity={incident.severity} />
          <Badge tone={state.tone}>{state.label}</Badge>
          <strong>Incident {incident.id}</strong>
          <span className="text-muted">{incidentCounts(incident)}</span>
        </div>
        <p className="text-muted" style={{ margin: 'var(--space-2) 0 0' }}>
          It stays open while any of its alerts is open or acknowledged. Its notice went out once, when it opened;
          later alerts of the event joined it without a notice of their own, unless one was worse than the incident.
        </p>
      </section>

      <section className="card">
        <h3 style={SECTION_HEADING}>Incident</h3>
        <DefinitionList label="Incident facts" rows={rows} />
      </section>

      <ProblemMap kind="incidents" id={incident.id} centerHostId={incident.root_host_id} />

      <IncidentPathMode key={incident.id} detail={detail} />

      <section className="card" aria-label="Alerts of the incident">
        <h3 style={SECTION_HEADING}>Alerts</h3>
        {alerts.length === 0 ? (
          <EmptyState compact message="None of its alerts is left: they were removed by retention." />
        ) : (
          <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
            {alerts.map((alert) => {
              const alertStatus = alertState(alert);
              return (
                <li
                  key={alert.id}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    flexWrap: 'wrap',
                    gap: 'var(--space-2)',
                    padding: '0.3rem 0 0.3rem 0.5rem',
                    borderLeft: `3px solid ${toneColor(severityTone(alert.severity))}`,
                    marginBottom: '0.3rem',
                  }}
                >
                  <SeverityBadge severity={alert.severity} size="sm" />
                  <Badge tone={alertStatus.tone} size="sm">
                    {alertStatus.label}
                  </Badge>
                  <DeviceLink
                    hostId={alert.host_id}
                    name={alert.host_id == null ? alertSubjectName(alert) : alert.hostname}
                    address={alert.ip_address}
                    style={{ fontWeight: 600 }}
                  />
                  <Link to={alertDetailLink(alert.id)}>{alert.metric}</Link>
                  {/* The reason line (lib/healthReason.ts), as on the alert list. */}
                  <span style={{ overflowWrap: 'anywhere' }}>
                    {alert.reason ? reasonLine(alert.reason, { sources: ALERT_SOURCES }) : alert.message}
                  </span>
                  <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
                    {formatBackendDateTime(alert.created_at)}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}
