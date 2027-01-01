// Monitoring > Alerts > one alert (/monitoring/alerts/:alertId): everything
// known about an alert (GET /api/monitoring/alerts/{id}): its facts, what
// raised it (the rule a link to its editor), the measured value against the
// threshold over time, the likely cause of an outage (`OutageCauseSection`), its own timeline (raised, notified on which channel,
// escalated, acknowledged, cleared or resolved), its handling (owner,
// acknowledge for a while or until resolved, resolve, notes), its host (inventory record, monitoring
// mode, the topology source device it is linked to), what to check next
// (the server's catalog, `WhatToCheck`), its show commands and their kept
// output (`AlertCommands`, with the jobs feature), diagnosis
// runbook runs on its device (`DeviceDiagnosis`, jobs too) and the related
// deployments, drift and alerts; Path Mode already filled in and the saved
// paths crossing its device (`AlertPathMode`); Suppress, Open device and, for route churn,
// Route history act on it. An id that is not a number, unknown or out of the caller's scope
// shows a not-found state.
import type { ReactNode } from 'react';
import { useMemo, useState } from 'react';
import { Link, useParams } from 'react-router';

import { ApiError } from '@/api/client';
import { useAlertCorrelation } from '@/api/deployments';
import { useMetricQuery } from '@/api/deviceDetail';
import {
  type AlertHostContext,
  type MonitoringAlertDetail,
  useAcknowledgeAlert,
  useAlertStopTargets,
  useMonitoringAlert,
} from '@/api/monitoring';
import { AlertCorrelationLists } from '@/components/AlertCorrelationLists';
import { Badge, SeverityBadge } from '@/components/Badge';
import { useAuthStatus } from '@/api/auth';
import { BusyButton } from '@/components/BusyButton';
import { DefinitionList } from '@/components/DefinitionList';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { FixOutcome } from '@/components/FixNotice';
import { LoadingState } from '@/components/LoadingState';
import { PageHeader } from '@/components/PageHeader';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { TimeSeriesChart, type ChartAnnotation } from '@/lib/echart';
import { useBaselineBand } from '@/lib/useBaselineBand';
import { alertSubjectName } from '@/lib/healthReason';
import { MONITORING_MODE_LABELS, monitoredByLabel, providerLabel, sourceDeviceBadge } from '@/lib/monitoringMode';
import { canUseFeature, canWriteFeature } from '@/lib/tabGating';
import { DeviceDiagnosis } from '@/pages/Jobs/DeviceDiagnosis';
import { ProposedFix } from '@/pages/Jobs/ProposedFix';
import { DeploymentCorrelationModal } from '@/pages/Deployments/DeploymentCorrelationModal';

import { AlertCommands } from './AlertCommands';
import { AlertLifecyclePanel } from './AlertLifecyclePanel';
import { AlertPathMode } from './AlertPathMode';
import { alertChartRange, alertCompareTo, alertFlowLink, alertSampleMetric, alertTimeline, alertValueSeries } from './alertDetailParts';
import { alertOrigin } from './alertOrigin';
import { OutageCauseSection } from './OutageCauseSection';
import { ProblemMap } from './ProblemMap';
import { baselineMetricOfAlert } from './baselineRules';
import {
  ROUTE_CHURN,
  alertCheckLink,
  alertRuleLink,
  alertState,
  alertSubjectLink,
  hostAlertsLink,
  parseAlertId,
  resolvedByText,
} from './helpers';
import { RouteSnapshotsModal } from './RouteSnapshotsModal';
import { incidentCounts, incidentLink } from './incidents';
import { BackupFailure, BACKUP_SUGGESTION_NOTE } from './BackupFailure';
import { VendorEvidence } from './VendorEvidence';
import { WhatToCheck } from './WhatToCheck';
import { CreateSuppressionModal } from './SuppressionsTab';
import { StopMonitoringDialogs } from './StopMonitoring';
import { useStopMonitoringAccess } from './useStopMonitoringAccess';
import { DeviceLink } from '@/components/DeviceLink';
import { TracePathLink } from '@/components/TracePathLink';
import { deviceMapPath } from '@/lib/mapPath';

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
  return <AlertDetailBody detail={query.isError ? { ...query.data, fix_proposal: undefined, fix_outcome: undefined } : query.data} />;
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
  // Write controls only for a user who may change monitoring (the server refuses the rest).
  const authStatus = useAuthStatus().data;
  const canWrite = canWriteFeature('monitoring', authStatus);
  const ackMut = useAcknowledgeAlert();
  const correlation = useAlertCorrelation(alert.id);
  const [deploymentId, setDeploymentId] = useState<number | null>(null);
  const [suppressing, setSuppressing] = useState(false);
  const [routeHistory, setRouteHistory] = useState(false);
  const [stopping, setStopping] = useState(false);
  // On a device: its monitoring mode. With none: a rule for what an integration collects.
  const access = useStopMonitoringAccess();
  const collected = useAlertStopTargets(alert.host_id == null && access.entities ? alert.id : null).data?.entities;
  const targets =
    alert.host_id != null
      ? access.devices
        ? { host_ids: [alert.host_id], entities: [] }
        : null
      : access.entities && collected?.length
        ? { host_ids: [], entities: collected }
        : null;
  const state = alertState(alert);
  const hostName = host?.hostname || alertSubjectName(alert);
  // No device: its probe, path test or feed; on a device: the probe or path test too.
  const subjectLink = alertSubjectLink(alert) ?? alertCheckLink(alert);
  const subjectName = alertSubjectName({ subject_kind: alert.subject_kind, subject_name: alert.subject_name });
  // A traffic alert on one interface: who is using it (the device Flow tab).
  const flowLink = canUseFeature('traffic-analysis', authStatus) ? alertFlowLink(alert, detail.interface) : null;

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
        {canWrite && state.label === 'Open' && (
          <BusyButton className="btn btn-sm btn-primary" busy={ackMut.isPending} onClick={() => void acknowledge()}>
            Acknowledge
          </BusyButton>
        )}
        {alert.host_id != null && (
          <>
            {/* A suppression is by device and metric: one with no device would hide every device's alerts. */}
            {canWrite && (
              <button type="button" className="btn btn-sm btn-secondary" onClick={() => setSuppressing(true)}>
                Suppress
              </button>
            )}
            {alert.metric === ROUTE_CHURN && (
              <button type="button" className="btn btn-sm btn-secondary" onClick={() => setRouteHistory(true)}>
                Route history
              </button>
            )}
            <Link className="btn btn-sm btn-secondary" to={hostAlertsLink(alert.host_id)}>
              All alerts of this device
            </Link>
            {canUseFeature('monitoring', authStatus) && (
              <Link className="btn btn-sm btn-secondary" to={alertCompareTo(alert, detail.interface_index) ?? ''}>
                Compare metrics
              </Link>
            )}
            <DeviceLink className="btn btn-sm btn-secondary" hostId={alert.host_id}>
              Open device
            </DeviceLink>
            <TracePathLink to={deviceMapPath(alert.host_id)} className="btn btn-sm btn-secondary" title="Open the Topology map zoomed in on this device">
              Show on map
            </TracePathLink>
            {flowLink && (
              <Link className="btn btn-sm btn-secondary" to={flowLink}>
                Top talkers on {detail.interface}
              </Link>
            )}
          </>
        )}
        {targets && (
          <button type="button" className="btn btn-sm btn-secondary" onClick={() => setStopping(true)}>
            Stop monitoring
          </button>
        )}
        {subjectLink && (
          <Link className="btn btn-sm btn-secondary" to={subjectLink}>
            Open {subjectName}
          </Link>
        )}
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
        {detail.incident && (
          <p style={{ margin: 'var(--space-2) 0 0' }}>
            Part of incident{' '}
            <Link to={incidentLink(detail.incident.id)}>{detail.incident.title || `Incident ${detail.incident.id}`}</Link>
            <span className="text-muted"> ({incidentCounts(detail.incident)})</span>
          </p>
        )}
      </section>

      <OutageCauseSection stored={alert.outage_cause} />

      <ProblemMap kind="alerts" id={alert.id} centerHostId={alert.host_id} />

      <AlertPathMode key={alert.id} alert={alert} host={host} />

      <AlertLifecyclePanel detail={detail} canWrite={canWrite} username={authStatus?.username ?? ''} />
      {canUseFeature('jobs', authStatus) && detail.fix_proposal && <ProposedFix fix={detail.fix_proposal} />}
      {canUseFeature('jobs', authStatus) && detail.fix_outcome && <div className="card card-sm"><FixOutcome fix={detail.fix_outcome} /></div>}

      <section className="card">
        <h3 style={SECTION_HEADING}>What raised it</h3>
        <p style={{ margin: 0 }}>
          {alertOrigin(alert, rule)}
          {rule && (
            <>
              {' '}
              <Link to={alertRuleLink(rule.id)}>Open the rule {rule.name}</Link>
            </>
          )}
        </p>
      </section>

      <VendorEvidence evidence={detail.vendor_evidence} />

      <BackupFailure failure={detail.backup_failure} />

      <WhatToCheck
        guidance={detail.guidance}
        hostId={alert.host_id}
        suggestionNote={detail.backup_failure ? BACKUP_SUGGESTION_NOTE : undefined}
      />

      {host && alert.host_id != null && canUseFeature('jobs', authStatus) && (
        <AlertCommands alertId={alert.id} deviceName={hostName} canRun={canWriteFeature('jobs', authStatus)} />
      )}

      {host && alert.host_id != null && (
        <DeviceDiagnosis key={alert.id} hostId={alert.host_id} deviceType={host.device_type} alertId={alert.id} />
      )}

      <AlertValueSection alert={alert} />

      <section className="card" aria-label="Timeline">
        <h3 style={SECTION_HEADING}>Timeline</h3>
        <AlertTimelineList detail={detail} />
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
      {/* Mounted per open: the form starts from this alert's device and metric each time. */}
      {suppressing && alert.host_id != null && (
        <CreateSuppressionModal
          isOpen
          onClose={() => setSuppressing(false)}
          initial={{
            name: `${hostName} ${alert.metric}`.slice(0, 200),
            hostId: alert.host_id,
            hostname: hostName,
            metric: alert.metric,
          }}
        />
      )}
      {stopping && targets && <StopMonitoringDialogs targets={targets} onClose={() => setStopping(false)} />}
      {routeHistory && alert.host_id != null && (
        <RouteSnapshotsModal hostId={alert.host_id} hostname={hostName} onClose={() => setRouteHistory(false)} />
      )}
    </div>
  );
}

/**
 * The measured value against the threshold over time: the stored samples of
 * the alert's metric on its device (``alertSampleMetric``) from an hour
 * before it was raised, the threshold as a line, and raised, acknowledged
 * and cleared marked; a baseline deviation alert shades the range learned
 * as normal for each hour. An alert with no device or no stored samples
 * says so.
 */
function AlertValueSection({ alert }: { alert: MonitoringAlertDetail['alert'] }) {
  const metric = alertSampleMetric(alert);
  const range = alertChartRange(alert.created_at);
  const query = useMetricQuery(metric ?? '', alert.host_id, range, metric != null);
  const series = useMemo(() => alertValueSeries(query.data?.data, alert.metric), [query.data, alert.metric]);
  const baselineMetric = alert.host_id != null ? baselineMetricOfAlert(alert.metric) : null;
  const normal = useBaselineBand(alert.host_id, baselineMetric, series, baselineMetric != null);
  const annotations = useMemo(() => {
    const marks: ChartAnnotation[] = [];
    if (alert.created_at) marks.push({ timestamp: alert.created_at, category: 'alert', title: 'Raised' });
    if (alert.acknowledged_at) marks.push({ timestamp: alert.acknowledged_at, title: 'Acknowledged' });
    if (alert.cleared_at) marks.push({ timestamp: alert.cleared_at, title: 'Cleared' });
    return marks;
  }, [alert.created_at, alert.acknowledged_at, alert.cleared_at]);
  const threshold = alert.threshold != null ? { value: alert.threshold, label: `Threshold ${alert.threshold}` } : undefined;
  const measured =
    alert.value != null
      ? `Read ${alert.value}${alert.threshold != null ? ` against the threshold ${alert.threshold}` : ''} when it was raised.`
      : null;

  return (
    <section className="card" aria-label="Value over time">
      <h3 style={SECTION_HEADING}>Value over time</h3>
      {measured && <p style={{ margin: '0 0 var(--space-2)' }}>{measured}</p>}
      {metric == null ? (
        <EmptyState compact message="Nothing is measured over time for an alert with no device." />
      ) : query.isError && !query.data ? (
        <QueryError what={`the ${alert.metric} samples`} query={query} />
      ) : !query.data ? (
        <LoadingState />
      ) : series[0].data.length === 0 ? (
        <EmptyState compact message={`No stored ${metric} samples of this device in the last ${range}.`} />
      ) : (
        <>
          <TimeSeriesChart
            series={series}
            downloadName={`${alert.metric} ${alert.hostname || alert.subject_name || `alert ${alert.id}`}`}
            yAxisName={alert.metric}
            threshold={threshold}
            annotations={annotations}
            band={normal.band}
          />
          {normal.caption && (
            <p className="text-muted" style={{ fontSize: 'var(--text-xs)', margin: 'var(--space-1) 0 0' }}>
              {normal.caption}
            </p>
          )}
        </>
      )}
    </section>
  );
}

/** The alert's own timeline (``alertTimeline``), oldest first. */
function AlertTimelineList({ detail }: { detail: MonitoringAlertDetail }) {
  const entries = alertTimeline(detail.alert, detail.notifications ?? [], detail.escalation_steps ?? []);
  if (entries.length === 0) return <EmptyState compact message="No moment of this alert is recorded." />;
  return (
    <ol className="stack stack-sm" style={{ margin: 0, paddingLeft: 'var(--space-4)' }}>
      {entries.map((e, i) => (
        <li key={`${e.kind}-${i}`}>
          <span className="text-muted">{formatBackendDateTime(e.at)}</span> · {e.text}
        </li>
      ))}
    </ol>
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
  if (alert.ack_expires_at && alert.state === 'acknowledged') {
    rows.push(['Acknowledged until', when(alert.ack_expires_at)]);
  }
  if (alert.state === 'resolved') {
    rows.push(['Resolved by', resolvedByText(alert.resolved_by) || '-']);
    if (alert.resolved_at) rows.push(['Resolved at', when(alert.resolved_at)]);
  }
  rows.push(['Owner', alert.owner || 'None']);
  if (alert.escalated) {
    rows.push(['Escalated at', when(alert.escalated_at)]);
    rows.push(['Escalations', String(alert.escalation_count ?? 1)]);
  }
  if (alert.rule_id) {
    rows.push([
      'Rule',
      rule ? (
        <Link to={alertRuleLink(rule.id)} title="Open this rule under Monitoring > Configure > Rules">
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
    ['Name', <DeviceLink hostId={host.host_id} name={host.hostname} address={host.ip_address} />],
    ['IP address', host.ip_address || '-'],
    ['Device type', host.device_type || '-'],
    ['Inventory group', host.group_name || '-'],
    ['Monitoring mode', host.monitoring_mode_source === 'group'
      ? `${mode} (from the group)`
      : host.monitoring_mode_source === 'kind'
        ? `${mode} (its device kind is not monitored)`
        : mode],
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
