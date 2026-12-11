// Monitoring > Alerts > one alert (/monitoring/alerts/:alertId): everything
// known about an alert (GET /api/monitoring/alerts/{id}): its facts, what
// raised it, its host (inventory record, monitoring mode, the topology
// source device it is linked to) and the related deployments, drift and
// alerts. An id that is not a number, unknown or out of the caller's scope
// shows a not-found state.
import type { ReactNode } from 'react';
import { useState } from 'react';
import { Link, useParams } from 'react-router';

import { ApiError } from '@/api/client';
import { useAlertCorrelation } from '@/api/deployments';
import {
  type AlertHostContext,
  type MonitoringAlertDetail,
  useAcknowledgeAlert,
  useMonitoringAlert,
} from '@/api/monitoring';
import { AlertCorrelationLists } from '@/components/AlertCorrelationLists';
import { Badge, SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { DefinitionList } from '@/components/DefinitionList';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { PageHeader } from '@/components/PageHeader';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { MONITORING_MODE_LABELS, monitoredByLabel, providerLabel, sourceDeviceBadge } from '@/lib/monitoringMode';
import { DeploymentCorrelationModal } from '@/pages/Deployments/DeploymentCorrelationModal';

import { alertOrigin } from './alertOrigin';
import { alertState, hostAlertsLink, parseAlertId } from './helpers';

const SECTION_HEADING = { marginBottom: '0.5rem' } as const;
const TWO_COLUMNS = {
  display: 'grid',
  gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 340px), 1fr))',
  gap: 'var(--space-4)',
} as const;

export function AlertDetail() {
  const { alertId: param } = useParams<{ alertId: string }>();
  const alertId = parseAlertId(param);
  const query = useMonitoringAlert(alertId);

  if (alertId == null) return <AlertNotFound />;
  if (query.isError && !query.data) {
    if (query.error instanceof ApiError && query.error.status === 404) return <AlertNotFound />;
    return (
      <div className="stack">
        <PageHeader title="Alert" />
        <QueryError what="the alert" query={query} />
      </div>
    );
  }
  if (!query.data) {
    return (
      <div className="stack">
        <PageHeader title="Alert" />
        <LoadingState text="Loading the alert…" />
      </div>
    );
  }
  return <AlertDetailBody detail={query.data} />;
}

function AlertNotFound() {
  return (
    <div className="stack">
      <PageHeader title="Alert not found" />
      <EmptyState
        message="This alert does not exist, or it is not visible to you."
        description="Alerts are removed by retention after a while, and an alert of a device outside your inventory groups is not shown."
        action={
          <Link className="btn btn-secondary" to="/monitoring/alerts">
            Back to Alerts
          </Link>
        }
      />
    </div>
  );
}

function AlertDetailBody({ detail }: { detail: MonitoringAlertDetail }) {
  const { alert, host, rule } = detail;
  const { alert: showDialog } = useDialogs();
  const ackMut = useAcknowledgeAlert();
  const correlation = useAlertCorrelation(alert.id);
  const [deploymentId, setDeploymentId] = useState<number | null>(null);
  const state = alertState(alert);
  const hostName = host?.hostname || alert.hostname || `Device #${alert.host_id}`;

  async function acknowledge() {
    try {
      await ackMut.mutateAsync(alert.id);
    } catch (e) {
      void showDialog({ message: (e as Error).message, variant: 'error' });
    }
  }

  return (
    <div className="stack">
      <PageHeader title={`${hostName} · ${alert.metric}`}>
        {!alert.acknowledged && (
          <BusyButton className="btn btn-sm btn-primary" busy={ackMut.isPending} onClick={() => void acknowledge()}>
            Acknowledge
          </BusyButton>
        )}
        <Link className="btn btn-sm btn-secondary" to={hostAlertsLink(alert.host_id)}>
          All alerts of this device
        </Link>
        <Link className="btn btn-sm btn-secondary" to={`/devices/${alert.host_id}`}>
          Open device
        </Link>
      </PageHeader>

      <section className="card" aria-label="Alert summary">
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 'var(--space-2)' }}>
          <SeverityBadge severity={alert.severity} />
          <Badge tone={state.tone}>{state.label}</Badge>
          {state.stillActive && (
            <Badge tone="warning" size="sm" title="Acknowledged, but the condition is still there. It clears on its own.">
              Still active
            </Badge>
          )}
          {alert.escalated ? (
            <Badge tone="danger" solid size="sm">
              Escalated
            </Badge>
          ) : null}
          <strong>{hostName}</strong>
          <span className="text-muted">{alert.metric}</span>
        </div>
        <p style={{ margin: 'var(--space-2) 0 0', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
          {alert.message || 'No message.'}
        </p>
      </section>

      <section className="card">
        <h3 style={SECTION_HEADING}>What raised it</h3>
        <p style={{ margin: 0 }}>{alertOrigin(alert, rule)}</p>
      </section>

      <div style={TWO_COLUMNS}>
        <section className="card">
          <h3 style={SECTION_HEADING}>Alert</h3>
          <DefinitionList label="Alert facts" rows={alertRows(detail)} />
        </section>
        <section className="card">
          <h3 style={SECTION_HEADING}>Device</h3>
          {host ? (
            <DefinitionList label="Device facts" rows={hostRows(host)} />
          ) : (
            <EmptyState compact message="The device of this alert is no longer in the inventory." />
          )}
        </section>
      </div>

      <section className="card">
        <h3 style={SECTION_HEADING}>Related</h3>
        {correlation.isError && !correlation.data ? (
          <QueryError what="the related changes and alerts" query={correlation} />
        ) : correlation.data ? (
          <AlertCorrelationLists data={correlation.data} onOpenDeployment={setDeploymentId} />
        ) : (
          <LoadingState />
        )}
      </section>

      <DeploymentCorrelationModal
        isOpen={deploymentId != null}
        onClose={() => setDeploymentId(null)}
        deploymentId={deploymentId}
      />
    </div>
  );
}

function when(value: string | null | undefined): string {
  return formatBackendDateTime(value);
}

function alertRows({ alert, rule }: MonitoringAlertDetail): [string, ReactNode][] {
  const rows: [string, ReactNode][] = [
    ['Alert type', alert.alert_type || '-'],
    ['Metric', alert.metric || '-'],
  ];
  if (alert.value != null) rows.push(['Value', String(alert.value)]);
  if (alert.threshold != null) rows.push(['Threshold', String(alert.threshold)]);
  rows.push(['Severity', <SeverityBadge severity={alert.severity} size="sm" />]);
  if (alert.escalated && alert.original_severity && alert.original_severity !== alert.severity) {
    rows.push(['Original severity', alert.original_severity]);
  }
  rows.push(['Occurrences', String(alert.occurrence_count ?? 1)]);
  rows.push(['Created', when(alert.created_at)]);
  rows.push(['Last seen', when(alert.last_seen_at)]);
  if (alert.cleared_at) rows.push(['Cleared', when(alert.cleared_at)]);
  if (alert.acknowledged) {
    rows.push(['Acknowledged by', alert.acknowledged_by || '-']);
    rows.push(['Acknowledged at', when(alert.acknowledged_at)]);
  }
  if (alert.escalated) {
    rows.push(['Escalated at', when(alert.escalated_at)]);
    rows.push(['Escalations', String(alert.escalation_count ?? 1)]);
  }
  if (alert.rule_id) {
    rows.push([
      'Rule',
      rule ? (
        <Link to="/monitoring/configure" title="Alert rules are edited under Monitoring > Configure">
          {rule.name} (#{rule.id})
        </Link>
      ) : (
        `#${alert.rule_id} (not available to you)`
      ),
    ]);
  }
  rows.push(['Alert id', String(alert.id)]);
  if (alert.dedup_key) rows.push(['Dedup key', <code>{alert.dedup_key}</code>]);
  return rows;
}

function hostRows(host: AlertHostContext): [string, ReactNode][] {
  const mode = MONITORING_MODE_LABELS[host.effective_monitoring_mode] ?? host.effective_monitoring_mode;
  const rows: [string, ReactNode][] = [
    ['Name', <Link to={`/devices/${host.host_id}`}>{host.hostname || `Device #${host.host_id}`}</Link>],
    ['IP address', host.ip_address || '-'],
    ['Device type', host.device_type || '-'],
    ['Inventory group', host.group_name || '-'],
    ['Monitoring mode', host.monitoring_mode_source === 'group' ? `${mode} (from the group)` : mode],
    ['Monitored by', monitoredByLabel(host)],
  ];
  if (!host.source_linked) {
    rows.push(['Topology source', 'Not linked to a topology source device']);
    return rows;
  }
  if (!host.source) {
    rows.push(['Topology source', 'Linked, no stored state for its device yet']);
    return rows;
  }
  const badge = sourceDeviceBadge(host.source);
  rows.push(
    ['Source provider', providerLabel(host.source.provider)],
    ['Source', host.source.org_name || '-'],
    ['Source device', host.source.name || host.source.device_id || '-'],
    [
      'Source state',
      <Badge tone={badge.tone} size="sm">
        {badge.label}
      </Badge>,
    ],
    ['State since', when(host.source.state_since)],
    ['Last collection', when(host.source.last_collected_at)],
  );
  return rows;
}
