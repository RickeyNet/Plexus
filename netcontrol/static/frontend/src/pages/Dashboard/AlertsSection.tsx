import { useState } from 'react';
import { Link } from 'react-router';

import type { DashboardAlert, TopologyProblem } from '@/api/dashboard';
import { useAcknowledgeAlert } from '@/api/monitoring';
import { Badge, SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { DeviceLink } from '@/components/DeviceLink';
import { useDialogs } from '@/components/DialogProvider-context';
import { MuteEntityModal } from '@/components/MuteEntityModal';
import { formatBackendDateTime, formatRelativeTime } from '@/lib/datetime';
import { alertSubjectName } from '@/lib/healthReason';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { alertDetailLink } from '@/pages/Monitoring/helpers';
import { ALERTS_BASE } from '@/pages/Monitoring/monitoringTabs';
import { topologyEntityPath } from '@/pages/Monitoring/topologyEntities';

import { CountLink } from './CountLink';
import { ALERT_ROWS, alertsBeyondCard } from './openAlerts';
import { describeProblem, problemLocation, topologyAvailabilityLink } from './sourceHealth';

// Everything down or degraded on integrations, the set the section counts.
const PROBLEMS_LINK = topologyAvailabilityLink(null, { state: 'problem' });

interface Props {
  /** The newest open alerts; the card lists the first of them. */
  alerts: DashboardAlert[];
  /** How many open alerts there are in all; `alerts` may hold fewer. */
  alertCount?: number;
  /** What is down / degraded on integrations (worst first); absent without the monitoring feature. */
  topologyProblems?: TopologyProblem[];
  /** How many there are in all; `topologyProblems` may hold fewer. */
  topologyProblemCount?: number;
  /** This user may acknowledge alerts and mute what integrations report (the monitoring write permission). */
  canAcknowledge?: boolean;
  /** An alert was acknowledged: the page drops it without waiting for its next refresh. */
  onAcknowledged?: (alertId: number) => void;
}

const TOPOLOGY_ROWS = 20;

export function AlertsSection({
  alerts,
  alertCount,
  topologyProblems = [],
  topologyProblemCount,
  canAcknowledge = false,
  onAcknowledged,
}: Props) {
  const problemTotal = Math.max(topologyProblemCount ?? 0, topologyProblems.length);
  const alertTotal = alertsBeyondCard(alerts, alertCount);
  const [muting, setMuting] = useState<TopologyProblem | null>(null);
  const { alert: showError } = useDialogs();
  const ackMut = useAcknowledgeAlert();
  const pendingAcks = usePendingKeys<number>();
  function acknowledge(id: number) {
    return pendingAcks.run(id, async () => {
      try {
        await ackMut.mutateAsync(id);
        onAcknowledged?.(id);
      } catch (e) {
        void showError({ message: (e as Error).message, variant: 'error' });
      }
    });
  }
  return (
    <div className="glass-card card dashboard-overview-card">
      <h3 className="dashboard-overview-title">Active Alerts</h3>
      {alerts.length === 0 && topologyProblems.length === 0 ? (
        <div style={{ padding: '1rem', textAlign: 'center', color: 'var(--text-muted)' }}>
          <svg
            width="40"
            height="40"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={1.5}
            style={{ opacity: 0.4, marginBottom: '0.5rem' }}
          >
            <polyline points="20 6 9 17 4 12" />
          </svg>
          <p style={{ margin: 0 }}>No active alerts &mdash; all systems nominal</p>
        </div>
      ) : (
        <>
          {alerts.slice(0, ALERT_ROWS).map((a, i) => {
            const sev = (a.severity ?? 'info').toLowerCase();
            const message = a.message ?? a.metric ?? '-';
            const about = a.hostname || alertSubjectName(a);
            return (
              <div className="dashboard-alert-item" key={a.id ?? `${a.created_at ?? ''}-${i}`}>
                <SeverityBadge severity={sev} size="sm" />
                {/* The device opens its page (rule 1); the message, why it is listed, opens the alert's detail page. */}
                <span className="dashboard-alert-host">
                  {a.host_id != null ? <DeviceLink hostId={a.host_id} name={a.hostname} /> : about}
                </span>
                <CountLink
                  to={a.id == null ? null : alertDetailLink(a.id)}
                  label={`Open the alert on ${about}: ${message}`}
                  className="dashboard-alert-link"
                >
                  <span className="dashboard-alert-msg">{message}</span>
                </CountLink>
                <span className="dashboard-alert-time">{a.created_at ? formatRelativeTime(a.created_at) : ''}</span>
                {canAcknowledge && a.id != null && (
                  <BusyButton
                    className="btn btn-sm btn-secondary"
                    busy={pendingAcks.isPending(a.id)}
                    aria-label={`Acknowledge the alert on ${about}`}
                    onClick={() => void acknowledge(a.id!)}
                  >
                    Acknowledge
                  </BusyButton>
                )}
              </div>
            );
          })}
          {alertTotal != null && (
            <div style={{ marginTop: '0.5rem', fontSize: '0.85em' }}>
              <Link to={ALERTS_BASE}>View all {alertTotal} in Monitoring &rarr; Alerts</Link>
            </div>
          )}
          {topologyProblems.length > 0 && (
            <>
              <h4 style={{ margin: '1rem 0 0.25rem', fontSize: '0.95em' }}>
                Integrations and cloud{' '}
                <span className="text-muted" style={{ fontWeight: 'normal', fontSize: '0.9em' }}>
                  (
                  <CountLink to={PROBLEMS_LINK} label={`Show all ${problemTotal} down or degraded on integrations`}>
                    {problemTotal} down or degraded
                  </CountLink>
                  )
                </span>
              </h4>
              {topologyProblems.slice(0, TOPOLOGY_ROWS).map((p) => (
                <div
                  className="dashboard-alert-item"
                  key={`${p.provider}:${p.org_ref}:${p.entity_type}:${p.entity_id}`}
                  title={describeProblem(p)}
                >
                  <Badge tone={p.state === 'down' ? 'danger' : 'warning'} solid={p.state === 'down'} size="sm">
                    {p.state}
                  </Badge>
                  <span className="dashboard-alert-host">
                    {p.provider_label} {p.type_label}
                  </span>
                  {/* The entity opens its view on Availability & SLA > Integrations: state, why, history, alerts. */}
                  <CountLink
                    to={topologyEntityPath(p)}
                    label={`Open ${p.provider_label} ${p.type_label} ${p.name}`}
                    className="dashboard-alert-link"
                  >
                    <span className="dashboard-alert-msg">
                      {p.name}
                      {problemLocation(p) ? ` ${problemLocation(p)}` : ''}
                      {p.raw_status && p.raw_status !== p.state ? ` - ${p.raw_status}` : ''}
                    </span>
                  </CountLink>
                  <span
                    className="dashboard-alert-time"
                    title={p.since ? `${p.state} since ${formatBackendDateTime(p.since)}` : undefined}
                  >
                    {p.since ? formatRelativeTime(p.since) : ''}
                  </span>
                  {canAcknowledge && (
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      aria-label={`Mute ${p.name}`}
                      onClick={() => setMuting(p)}
                    >
                      Mute
                    </button>
                  )}
                </div>
              ))}
              {problemTotal > TOPOLOGY_ROWS && (
                <div style={{ marginTop: '0.5rem', fontSize: '0.85em' }}>
                  <Link to={PROBLEMS_LINK}>
                    View all {problemTotal} in Monitoring &rarr; Availability &amp; SLA &rarr; Integrations
                  </Link>
                </div>
              )}
            </>
          )}
        </>
      )}
      {muting && <MuteEntityModal target={muting} onClose={() => setMuting(null)} />}
    </div>
  );
}
