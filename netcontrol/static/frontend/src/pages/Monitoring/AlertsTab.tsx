import { useMemo, useState } from 'react';
import { Link } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { Badge, SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import {
  MONITORING_PAGE_SIZE,
  useAcknowledgeAlert,
  useAcknowledgeMatchingAlerts,
  useBulkAcknowledgeAlerts,
  useBulkResolveAlerts,
  monitoringAlertsExportPath,
  useMonitoringAlerts,
  usePreviewResolveMatchingAlerts,
  useResolveAlert,
  useResolveMatchingAlerts,
  type MonitoringAlert,
} from '@/api/monitoring';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Pager } from '@/components/Pager';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { alertSubjectName, reasonLine } from '@/lib/healthReason';
import { countLabel, formatCount } from '@/lib/formatCount';
import { canWriteFeature } from '@/lib/tabGating';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { useFilterOffset } from '@/lib/useFilterOffset';
import { useParamFilter, useParamText, useSetParams } from '@/lib/useLinkedParam';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { severityTone, toneColor } from '@/lib/severity';
import {
  ALERTS_ABOUT_PARAM,
  ALERTS_ACK_CHOICES,
  ALERTS_ACK_PARAM,
  ALERTS_CHURN_PARAM,
  ALERTS_HOST_PARAM,
  ALERTS_METRIC_PARAM,
  ALERTS_OWNER_PARAM,
  ALERTS_RULE_PARAM,
  ALERTS_SEARCH_MAX,
  ALERTS_SEARCH_PARAM,
  ALERTS_SEVERITY_PARAM,
  ALERTS_SOURCE_PARAM,
  ALERTS_SUBJECT_KIND_PARAM,
  ALERTS_SUBJECT_REF_PARAM,
  ALERT_SOURCES,
  ALERT_SOURCE_FILTERS,
  ackAllMatchingMessage,
  alertDetailLink,
  alertMatchFilter,
  alertRuleLink,
  alertSourceEntries,
  alertCheckLink,
  alertState,
  alertSubjectLink,
  alertsAckParam,
  alertsEmptyState,
  alertsFilter,
  defaultAlertsAck,
  offersAckAllMatching,
  offersResolveAllMatching,
  parseAlertId,
  parseAlertsAbout,
  parseAlertsAck,
  parseAlertsChurn,
  parseAlertsHost,
  parseAlertsMetric,
  parseAlertsOwner,
  parseAlertsSeverity,
  parseAlertsSource,
  parseAlertsSubjectKind,
  parseAlertsSubjectRef,
  resolveAllMatchingMessage,
  resolvedByText,
  type AlertsAck,
} from './helpers';
import { AlertGroups } from './AlertGroups';
import {
  ALERT_GROUP_CHOICES,
  ALERTS_GROUP_BY_PARAM,
  ALERTS_GROUP_KEY_PARAM,
  ALERTS_GROUP_NAME_PARAM,
  alertGroupByLabel,
  alertGroupName,
  parseAlertsGroupBy,
  parseAlertsGroupKey,
} from './alertGrouping';
import { AlertSourceEntriesPanel } from './AlertSourceEntriesPanel';
import { incidentLink } from './incidents';
import { DeviceLink } from '@/components/DeviceLink';
import { TracePathLink } from '@/components/TracePathLink';
import { deviceMapPath } from '@/lib/mapPath';

export function AlertsTab() {
  const { alert, confirm } = useDialogs();
  // Every filter is a query parameter, so a filtered view can be bookmarked
  // and linked to (the topology map links to one host's alerts, a feed
  // panel to the alerts its integration raised).
  const [hostId] = useParamFilter(ALERTS_HOST_PARAM, parseAlertsHost);
  const [query, setQuery] = useParamText(ALERTS_SEARCH_PARAM, ALERTS_SEARCH_MAX);
  const [sourceParam, setSource] = useParamFilter(ALERTS_SOURCE_PARAM, parseAlertsSource);
  const [severityParam, setSeverity] = useParamFilter(ALERTS_SEVERITY_PARAM, parseAlertsSeverity);
  const [ackParam, setAckParam] = useParamFilter(ALERTS_ACK_PARAM, parseAlertsAck);
  const [churnParam, setChurn] = useParamFilter(ALERTS_CHURN_PARAM, parseAlertsChurn);
  // One rule's alerts: an alert rule by id, a syslog or trap rule by its metric (Configure > Rules links here).
  const [ruleId, setRuleId] = useParamFilter(ALERTS_RULE_PARAM, parseAlertId);
  const [metricParam, setMetric] = useParamFilter(ALERTS_METRIC_PARAM, parseAlertsMetric);
  // The signed-in user's alerts (`me`) or nobody's (`none`).
  const [ownerParam, setOwner] = useParamFilter(ALERTS_OWNER_PARAM, parseAlertsOwner);
  // The alerts about one thing, by its id or key (a probe, service, entity, access point, certificate...).
  const [subjectKind] = useParamFilter(ALERTS_SUBJECT_KIND_PARAM, parseAlertsSubjectKind);
  const [subjectRef] = useParamFilter(ALERTS_SUBJECT_REF_PARAM, parseAlertsSubjectRef);
  const [about] = useParamFilter(ALERTS_ABOUT_PARAM, parseAlertsAbout);
  const subject = subjectKind && subjectRef ? { subject_kind: subjectKind, subject_ref: subjectRef } : null;
  // Grouped (`group_by`), or one opened group listed (`group_key` too).
  const [groupBy] = useParamFilter(ALERTS_GROUP_BY_PARAM, parseAlertsGroupBy);
  const [groupKey] = useParamFilter(ALERTS_GROUP_KEY_PARAM, parseAlertsGroupKey);
  const [groupName] = useParamFilter(ALERTS_GROUP_NAME_PARAM, parseAlertsGroupKey);
  const grouped = groupBy != null && groupKey == null;
  const openedGroup = groupBy != null && groupKey != null ? { group_by: groupBy, group_key: groupKey } : null;
  const authStatus = useAuthStatus().data;
  const metric = metricParam ?? '';
  const setParams = useSetParams();
  const source = sourceParam ?? '';
  const severity = severityParam ?? '';
  const routeChurnOnly = churnParam === true;
  // A host's alerts open with the acknowledged ones still active in view too.
  const ackFilter = ackParam ?? defaultAlertsAck(hostId != null);
  const [selected, setSelected] = useState<Set<number>>(new Set());

  // Every filter runs on the server over all alerts; it sends one page,
  // newest first. A new filter starts again on the newest page.
  const search = useDebouncedValue(query.trim());
  const filter = {
    ...alertsFilter({
      ackFilter,
      severity,
      search,
      routeChurnOnly,
      source,
      metric,
      owner: ownerParam,
      username: authStatus?.username,
    }),
    ...(hostId != null ? { host_id: hostId } : {}),
    ...(ruleId != null ? { rule_id: ruleId } : {}),
    ...(subject ?? {}),
    ...(openedGroup ?? {}),
  };
  const [offset, setOffset] = useFilterOffset(filter);
  const alerts = useMonitoringAlerts({ ...filter, offset }, { enabled: !grouped });
  // Write controls only for a user who may change monitoring (the server refuses the rest).
  const canWrite = canWriteFeature('monitoring', authStatus);
  const ackMut = useAcknowledgeAlert();
  const resolveMut = useResolveAlert();
  const bulkMut = useBulkAcknowledgeAlerts();
  const bulkResolveMut = useBulkResolveAlerts();
  const matchingMut = useAcknowledgeMatchingAlerts();
  const previewResolveMut = usePreviewResolveMatchingAlerts();
  const resolveMatchingMut = useResolveMatchingAlerts();
  const pendingAcks = usePendingKeys<number>();

  const rows = useMemo(() => alerts.data?.alerts ?? [], [alerts.data]);
  const total = alerts.data?.total ?? 0;
  const unackedIds = useMemo(() => rows.filter((a) => !a.acknowledged).map((a) => a.id), [rows]);
  // More alerts match than this page shows: offer to acknowledge them all.
  const showAckMatching = Boolean(alerts.data) && offersAckAllMatching(ackFilter, total, rows.length);
  const showResolveMatching = Boolean(alerts.data) && offersResolveAllMatching(ackFilter, total, rows.length);
  // A vendor feed or Cato check keeps entries of its own, listed under the alerts.
  const entries = alertSourceEntries(source);
  const empty = alertsEmptyState({
    ackFilter,
    severity,
    search,
    source,
    routeChurnOnly,
    hostId,
    ruleId,
    metric,
    owner: ownerParam,
    // An opened group narrows the list as a subject does.
    subject: subject != null || openedGroup != null,
  });
  const visibleSelected = useMemo(() => {
    const set = new Set(unackedIds);
    return [...selected].filter((id) => set.has(id));
  }, [selected, unackedIds]);

  function toggleSelect(id: number, checked: boolean) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  function toggleSelectAll(checked: boolean) {
    setSelected(checked ? new Set(unackedIds) : new Set());
  }

  function bulkAck(ids: number[]) {
    if (!ids.length) return;
    bulkMut.mutate(ids, {
      onSuccess: () => setSelected(new Set()),
      onError: (e) => { void alert({ message: (e as Error).message, variant: 'error' }); },
    });
  }

  async function ackAll() {
    const count = unackedIds.length;
    const plural = count === 1 ? '' : 's';
    // The button acts on the alerts on screen, which is one page of them.
    const others = total - rows.length;
    const message =
      others > 0
        ? `Acknowledge the ${count} unacknowledged alert${plural} on this page? ` +
          `The other ${others.toLocaleString()} matching alert${others === 1 ? '' : 's'}, on other pages, ` +
          `${others === 1 ? 'is' : 'are'} not changed.`
        : `Acknowledge all ${count} unacknowledged alert${plural} shown by the current filters?`;
    const ok = await confirm({
      title: 'Acknowledge this page',
      message,
      confirmLabel: 'Acknowledge page',
      confirmVariant: 'primary',
    });
    if (ok) bulkAck(unackedIds);
  }

  // Every unacknowledged alert the list's filters match, on every page
  // (the host, search, severity, source and route churn of the request).
  async function ackAllMatching() {
    const match = alertMatchFilter(filter);
    const ok = await confirm({
      title: 'Acknowledge all matching alerts',
      message: ackAllMatchingMessage(ackFilter, total, match),
      confirmLabel: 'Acknowledge all matching',
      confirmVariant: 'primary',
    });
    if (!ok) return;
    try {
      const result = await matchingMut.mutateAsync(match);
      setSelected(new Set());
      void alert({
        title: 'Alerts acknowledged',
        message: `${countLabel(result.acknowledged, 'alert was', 'alerts were')} acknowledged.`,
      });
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }

  // Every alert the list's filters match that is not resolved, on every page.
  // The server counts first: only it knows which of them this user may change.
  async function resolveAllMatching() {
    const match = alertMatchFilter(filter);
    const request = { ...match, state: filter.state };
    try {
      const preview = await previewResolveMut.mutateAsync(request);
      if (!preview.matching) {
        void alert({ title: 'Nothing to resolve', message: 'No alert you may change matches the current filters.' });
        return;
      }
      const ok = await confirm({
        title: 'Resolve all matching alerts',
        message: resolveAllMatchingMessage(ackFilter, preview.matching, match),
        confirmLabel: 'Resolve all matching',
        confirmVariant: 'primary',
      });
      if (!ok) return;
      const result = await resolveMatchingMut.mutateAsync({ ...request, max_id: preview.max_id });
      setSelected(new Set());
      void alert({
        title: 'Alerts resolved',
        message: `${countLabel(result.resolved, 'alert was', 'alerts were')} resolved.`,
      });
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }

  function ackOne(id: number) {
    return pendingAcks.run(id, async () => {
      try {
        await ackMut.mutateAsync(id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  function resolveOne(id: number) {
    return pendingAcks.run(id, async () => {
      try {
        await resolveMut.mutateAsync({ alertId: id });
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  async function bulkResolve(ids: number[]) {
    if (!ids.length) return;
    const ok = await confirm({
      title: 'Resolve selected alerts',
      message: `Resolve ${countLabel(ids.length, 'alert', 'alerts')}? If a condition is still there, its next check opens a new alert.`,
      confirmLabel: 'Resolve',
      confirmVariant: 'primary',
    });
    if (!ok) return;
    bulkResolveMut.mutate(ids, {
      onSuccess: () => setSelected(new Set()),
      onError: (e) => { void alert({ message: (e as Error).message, variant: 'error' }); },
    });
  }

  return (
    <div>
      <div className="toolbar">
        <input
          className="form-input form-input-sm"
          placeholder="Search device, message or alert type…"
          aria-label="Search alerts"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          maxLength={ALERTS_SEARCH_MAX}
          style={{ flex: 1, minWidth: 200 }}
        />
        <select className="form-select form-select-sm" aria-label="Filter by source" value={source} onChange={(e) => setSource(e.target.value || null)}>
          <option value="">All sources</option>
          {ALERT_SOURCE_FILTERS.map((s) => (
            <option key={s.key} value={s.key}>
              {s.label}
            </option>
          ))}
        </select>
        <select className="form-select form-select-sm" aria-label="Filter by severity" value={severity} onChange={(e) => setSeverity(e.target.value || null)}>
          <option value="">All severities</option>
          <option value="critical">Critical</option>
          <option value="warning">Warning</option>
          <option value="info">Info</option>
        </select>
        <select
          className="form-select form-select-sm"
          aria-label="Filter by state"
          value={ackFilter}
          onChange={(e) => setAckParam(alertsAckParam(e.target.value as AlertsAck, hostId != null))}
        >
          {ALERTS_ACK_CHOICES.map((c) => (
            <option key={c.value} value={c.value}>
              {c.label}
            </option>
          ))}
        </select>
        <select
          className="form-select form-select-sm"
          aria-label="Filter by owner"
          value={ownerParam ?? ''}
          onChange={(e) => setOwner(e.target.value || null)}
        >
          <option value="">Any owner</option>
          <option value="me">Owned by me</option>
          <option value="none">No owner</option>
        </select>
        <select
          className="form-select form-select-sm"
          aria-label="Group alerts"
          value={groupBy ?? ''}
          onChange={(e) =>
            setParams({
              [ALERTS_GROUP_BY_PARAM]: e.target.value || null,
              [ALERTS_GROUP_KEY_PARAM]: null,
              [ALERTS_GROUP_NAME_PARAM]: null,
            })
          }
        >
          <option value="">Not grouped</option>
          {ALERT_GROUP_CHOICES.map((c) => (
            <option key={c.value} value={c.value}>
              Group by {c.label.toLowerCase()}
            </option>
          ))}
        </select>
        <a
          className="btn btn-sm btn-ghost"
          href={monitoringAlertsExportPath(filter)}
          download="alerts.csv"
          title="Download every alert matching the filters (all pages) as a CSV file"
        >
          Export CSV
        </a>
        <button
          type="button"
          className={`btn btn-sm ${routeChurnOnly ? 'btn-primary' : 'btn-ghost'}`}
          aria-pressed={routeChurnOnly}
          onClick={() => setChurn(routeChurnOnly ? null : '1')}
        >
          Route churn
        </button>
        {hostId != null && (
          <Badge
            tone="info"
            // Every host's alerts, with the acknowledgement filter shown kept.
            onClick={() => setParams({ [ALERTS_HOST_PARAM]: null, [ALERTS_ACK_PARAM]: alertsAckParam(ackFilter, false) })}
            title="Show the alerts of every device"
          >
            Device: {rows.find((a) => a.host_id === hostId)?.hostname || `#${hostId}`} ×
          </Badge>
        )}
        {ruleId != null && (
          <Badge tone="info" onClick={() => setRuleId(null)} title="Show the alerts of every rule">
            Rule: {rows.find((a) => a.rule_id === ruleId)?.rule_name || `#${ruleId}`} ×
          </Badge>
        )}
        {subject && (
          <Badge
            tone="info"
            onClick={() =>
              setParams({ [ALERTS_SUBJECT_KIND_PARAM]: null, [ALERTS_SUBJECT_REF_PARAM]: null, [ALERTS_ABOUT_PARAM]: null })
            }
            title="Show the alerts of everything"
          >
            About: {about || subject.subject_ref} ×
          </Badge>
        )}
        {openedGroup && (
          <Badge
            tone="info"
            onClick={() => setParams({ [ALERTS_GROUP_KEY_PARAM]: null, [ALERTS_GROUP_NAME_PARAM]: null })}
            title="Back to the groups"
          >
            {alertGroupByLabel(openedGroup.group_by)}:{' '}
            {groupName || alertGroupName(openedGroup.group_by, { key: openedGroup.group_key, name: '' })} ×
          </Badge>
        )}
        {metric && !routeChurnOnly && (
          <Badge tone="info" onClick={() => setMetric(null)} title="Show the alerts of every metric">
            Metric: {metric} ×
          </Badge>
        )}
      </div>

      {grouped ? (
        <AlertGroups groupBy={groupBy} filter={filter} emptyMessage={empty.message} />
      ) : (
        <>
        {alerts.error && !alerts.data ? (
          <QueryError what="alerts" query={alerts} />
        ) : (
          alerts.isPending && <LoadingState />
        )}
        {alerts.data && rows.length === 0 && (
          <EmptyState
            message={empty.message}
            description={
              empty.showAcknowledged ? 'Acknowledged alerts are not listed here, even while their condition lasts.' : undefined
            }
            action={
              empty.showAcknowledged ? (
                <button
                  type="button"
                  className="btn btn-sm btn-secondary"
                  onClick={() => setAckParam(alertsAckParam('ack', hostId != null))}
                >
                  Show acknowledged alerts
                </button>
              ) : undefined
            }
          />
        )}

        {canWrite && (unackedIds.length > 0 || showAckMatching || showResolveMatching) && (
          <div className="toolbar">
            {unackedIds.length > 0 && (
              <>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.3rem', cursor: 'pointer', fontSize: '0.9em' }}>
                  <input
                    type="checkbox"
                    checked={visibleSelected.length > 0 && visibleSelected.length === unackedIds.length}
                    onChange={(e) => toggleSelectAll(e.target.checked)}
                  />
                  Select all ({unackedIds.length})
                </label>
                <BusyButton
                  className="btn btn-sm btn-primary"
                  busy={bulkMut.isPending}
                  disabled={visibleSelected.length === 0}
                  onClick={() => bulkAck(visibleSelected)}
                >
                  Acknowledge Selected ({visibleSelected.length})
                </BusyButton>
                <BusyButton
                  className="btn btn-sm btn-secondary"
                  busy={bulkResolveMut.isPending}
                  disabled={visibleSelected.length === 0}
                  onClick={() => void bulkResolve(visibleSelected)}
                >
                  Resolve Selected ({visibleSelected.length})
                </BusyButton>
                <BusyButton
                  className="btn btn-sm btn-secondary"
                  busy={bulkMut.isPending}
                  onClick={() => void ackAll()}
                >
                  Acknowledge page ({unackedIds.length})
                </BusyButton>
              </>
            )}
            {showAckMatching && (
              <BusyButton
                className="btn btn-sm btn-secondary"
                busy={matchingMut.isPending}
                title="Acknowledge every unacknowledged alert the current filters match, on every page"
                onClick={() => void ackAllMatching()}
              >
                {ackFilter === 'open' ? `Acknowledge all matching (${formatCount(total)})` : 'Acknowledge all matching'}
              </BusyButton>
            )}
            {showResolveMatching && (
              <BusyButton
                className="btn btn-sm btn-secondary"
                busy={previewResolveMut.isPending || resolveMatchingMut.isPending}
                title="Resolve every alert the current filters match, on every page"
                onClick={() => void resolveAllMatching()}
              >
                Resolve all matching
              </BusyButton>
            )}
          </div>
        )}

        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem' }}>
          {rows.map((a) => (
            <AlertRow
              key={a.id}
              alert={a}
              checked={selected.has(a.id)}
              canWrite={canWrite}
              onToggle={(c) => toggleSelect(a.id, c)}
              isAcking={pendingAcks.isPending(a.id)}
              onAck={() => void ackOne(a.id)}
              onResolve={() => void resolveOne(a.id)}
            />
          ))}
        </div>
        <Pager offset={offset} pageSize={MONITORING_PAGE_SIZE} total={total} onChange={setOffset} />
        </>
      )}

      {entries && !grouped && !openedGroup && <AlertSourceEntriesPanel key={source} entries={entries} />}
    </div>
  );
}

function AlertRow({
  alert,
  checked,
  canWrite,
  onToggle,
  isAcking,
  onAck,
  onResolve,
}: {
  alert: MonitoringAlert;
  checked: boolean;
  canWrite: boolean;
  onToggle: (checked: boolean) => void;
  isAcking: boolean;
  onAck: () => void;
  onResolve: () => void;
}) {
  const occurrences = alert.occurrence_count ?? 1;
  const state = alertState(alert);
  const subjectLink = alertSubjectLink(alert);
  const checkLink = alertCheckLink(alert);
  // The reason line (lib/healthReason.ts) says what, against what, since when and what raised it.
  const reason = alert.reason ? reasonLine(alert.reason, { sources: ALERT_SOURCES }) : '';
  return (
    <div className="card card-sm" style={{ borderLeft: `3px solid ${toneColor(severityTone(alert.severity))}` }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.4rem' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
          {canWrite && !alert.acknowledged && (
            <input
              type="checkbox"
              checked={checked}
              onChange={(e) => onToggle(e.target.checked)}
              aria-label={`Select alert: ${alertSubjectName(alert)} ${alert.metric}`}
            />
          )}
          <SeverityBadge severity={alert.severity} />
          {/* The API sends escalated as 0 or 1: a bare `&&` would print the 0. */}
          {alert.escalated ? (
            <Badge tone="danger" solid size="sm">
              Escalated
            </Badge>
          ) : null}
          {occurrences > 1 && (
            <Badge size="sm" title={`Seen ${occurrences} times`}>
              {occurrences}x
            </Badge>
          )}
          <Badge tone={state.tone} size="sm">
            {state.label}
          </Badge>
          {/* No host: the probe, path test or vendor feed entry it is about, linked to its list. */}
          {subjectLink ? (
            <Link to={subjectLink} style={{ fontWeight: 600 }}>
              {alertSubjectName(alert)}
            </Link>
          ) : (
            <DeviceLink
              hostId={alert.host_id}
              name={alert.host_id == null ? alertSubjectName(alert) : alert.hostname}
              address={alert.ip_address}
              style={{ fontWeight: 600 }}
            />
          )}
          {/* A probe or path test on a device: the device above, the check it raised from here. */}
          {checkLink && !subjectLink && (
            <Link to={checkLink}>
              {alertSubjectName({ subject_kind: alert.subject_kind, subject_name: alert.subject_name })}
            </Link>
          )}
          <Link
            to={alertDetailLink(alert.id)}
            title="Open this alert's details"
            className="text-muted"
            style={{ fontSize: '0.85em' }}
          >
            {alert.metric}
          </Link>
        </div>
        <div style={{ display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
          {/* Grouped with the other alerts of its event (netcontrol/incidents.py). */}
          {alert.incident_id != null && (
            <Link className="btn btn-sm btn-ghost" to={incidentLink(alert.incident_id)} title="The incident it is part of">
              Incident {alert.incident_id}
            </Link>
          )}
          <Link className="btn btn-sm btn-ghost" to={alertDetailLink(alert.id)}>
            Details
          </Link>
          {alert.host_id != null && (
            <TracePathLink to={deviceMapPath(alert.host_id)} className="btn btn-sm btn-ghost" title="Open the Topology map zoomed in on this device">
              Map
            </TracePathLink>
          )}
          {alert.acknowledged && alert.still_active ? (
            <Badge tone="warning" size="sm" title="Acknowledged, but the condition is still there. It clears on its own.">
              Still active
            </Badge>
          ) : null}
          {alert.owner ? (
            <Badge size="sm" title="The user who owns this alert">
              Owner: {alert.owner}
            </Badge>
          ) : null}
          {state.label === 'Resolved' ? (
            <span style={{ color: 'var(--success)', fontSize: '0.8em' }}>
              Resolved{resolvedByText(alert.resolved_by) ? ` by ${resolvedByText(alert.resolved_by)}` : ''}
            </span>
          ) : alert.acknowledged ? (
            <span style={{ color: 'var(--success)', fontSize: '0.8em' }}>
              Acknowledged{alert.acknowledged_by ? ` by ${alert.acknowledged_by}` : ''}
              {alert.ack_expires_at ? ` until ${formatBackendDateTime(alert.ack_expires_at)}` : ''}
            </span>
          ) : canWrite ? (
            <BusyButton className="btn btn-sm btn-secondary" busy={isAcking} onClick={onAck}>Acknowledge</BusyButton>
          ) : null}
          {canWrite && state.label !== 'Resolved' && (
            <BusyButton className="btn btn-sm btn-ghost" busy={isAcking} onClick={onResolve}>Resolve</BusyButton>
          )}
        </div>
      </div>
      <div style={{ marginTop: '0.3rem', fontSize: '0.9em' }}>{reason || alert.message}</div>
      <div className="text-muted" style={{ marginTop: '0.2rem', fontSize: '0.8em' }}>
        Since {formatBackendDateTime(alert.created_at)}
        {occurrences > 1 && ` · Last seen: ${formatBackendDateTime(alert.last_seen_at)}`}
        {alert.cleared_at && ` · Cleared: ${formatBackendDateTime(alert.cleared_at)}`}
        {alert.rule_id ? (
          <>
            {' · Rule: '}
            <Link to={alertRuleLink(alert.rule_id)}>{alert.rule_name || `#${alert.rule_id}`}</Link>
          </>
        ) : null}
      </div>
    </div>
  );
}
