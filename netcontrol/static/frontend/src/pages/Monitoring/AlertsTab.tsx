import { useMemo, useState } from 'react';
import { Link } from 'react-router';

import { Badge, SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import {
  MONITORING_PAGE_SIZE,
  useAcknowledgeAlert,
  useAcknowledgeMatchingAlerts,
  useBulkAcknowledgeAlerts,
  useMonitoringAlerts,
  type MonitoringAlert,
} from '@/api/monitoring';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Pager } from '@/components/Pager';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { countLabel, formatCount } from '@/lib/formatCount';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { useFilterOffset } from '@/lib/useFilterOffset';
import { useParamFilter, useParamText, useSetParams } from '@/lib/useLinkedParam';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { severityTone, toneColor } from '@/lib/severity';
import {
  ALERTS_ACK_PARAM,
  ALERTS_CHURN_PARAM,
  ALERTS_HOST_PARAM,
  ALERTS_SEARCH_MAX,
  ALERTS_SEARCH_PARAM,
  ALERTS_SEVERITY_PARAM,
  ALERTS_SOURCE_PARAM,
  ALERT_SOURCES,
  ROUTE_CHURN,
  ackAllMatchingMessage,
  alertDetailLink,
  alertMatchFilter,
  alertsAckParam,
  alertsEmptyState,
  alertsFilter,
  defaultAlertsAck,
  offersAckAllMatching,
  parseAlertsAck,
  parseAlertsChurn,
  parseAlertsHost,
  parseAlertsSeverity,
  parseAlertsSource,
  type AlertsAck,
} from './helpers';
import { RouteSnapshotsModal } from './RouteSnapshotsModal';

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
  const setParams = useSetParams();
  const source = sourceParam ?? '';
  const severity = severityParam ?? '';
  const routeChurnOnly = churnParam === true;
  // A host's alerts open with the acknowledged ones still active in view too.
  const ackFilter = ackParam ?? defaultAlertsAck(hostId != null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [historyHost, setHistoryHost] = useState<{ id: number; hostname: string } | null>(null);

  // Every filter runs on the server over all alerts; it sends one page,
  // newest first. A new filter starts again on the newest page.
  const search = useDebouncedValue(query.trim());
  const filter = {
    ...alertsFilter({ ackFilter, severity, search, routeChurnOnly, source }),
    ...(hostId != null ? { host_id: hostId } : {}),
  };
  const [offset, setOffset] = useFilterOffset(filter);
  const alerts = useMonitoringAlerts({ ...filter, offset });
  const ackMut = useAcknowledgeAlert();
  const bulkMut = useBulkAcknowledgeAlerts();
  const matchingMut = useAcknowledgeMatchingAlerts();
  const pendingAcks = usePendingKeys<number>();

  const rows = useMemo(() => alerts.data?.alerts ?? [], [alerts.data]);
  const total = alerts.data?.total ?? 0;
  const unackedIds = useMemo(() => rows.filter((a) => !a.acknowledged).map((a) => a.id), [rows]);
  // More alerts match than this page shows: offer to acknowledge them all.
  const showAckMatching = Boolean(alerts.data) && offersAckAllMatching(ackFilter, total, rows.length);
  const empty = alertsEmptyState({ ackFilter, severity, search, source, routeChurnOnly, hostId });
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

  function ackOne(id: number) {
    return pendingAcks.run(id, async () => {
      try {
        await ackMut.mutateAsync(id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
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
          {ALERT_SOURCES.map((s) => (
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
          aria-label="Filter by acknowledgement"
          value={ackFilter}
          onChange={(e) => setAckParam(alertsAckParam(e.target.value as AlertsAck, hostId != null))}
        >
          <option value="open">Unacknowledged</option>
          <option value="ack">Acknowledged</option>
          <option value="all">All</option>
        </select>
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
      </div>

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

      {(unackedIds.length > 0 || showAckMatching) && (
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
        </div>
      )}

      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem' }}>
        {rows.map((a) => (
          <AlertRow
            key={a.id}
            alert={a}
            checked={selected.has(a.id)}
            onToggle={(c) => toggleSelect(a.id, c)}
            isAcking={pendingAcks.isPending(a.id)}
            onAck={() => void ackOne(a.id)}
            onRouteHistory={
              a.metric === ROUTE_CHURN
                ? () => setHistoryHost({ id: a.host_id, hostname: a.hostname ?? '' })
                : undefined
            }
          />
        ))}
      </div>
      <Pager offset={offset} pageSize={MONITORING_PAGE_SIZE} total={total} onChange={setOffset} />

      {historyHost && (
        <RouteSnapshotsModal
          hostId={historyHost.id}
          hostname={historyHost.hostname}
          onClose={() => setHistoryHost(null)}
        />
      )}
    </div>
  );
}

function AlertRow({
  alert,
  checked,
  onToggle,
  isAcking,
  onAck,
  onRouteHistory,
}: {
  alert: MonitoringAlert;
  checked: boolean;
  onToggle: (checked: boolean) => void;
  isAcking: boolean;
  onAck: () => void;
  /** Set for route_churn alerts: opens the host's route-table history. */
  onRouteHistory?: () => void;
}) {
  const occurrences = alert.occurrence_count ?? 1;
  return (
    <div className="card card-sm" style={{ borderLeft: `3px solid ${toneColor(severityTone(alert.severity))}` }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.4rem' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
          {!alert.acknowledged && (
            <input
              type="checkbox"
              checked={checked}
              onChange={(e) => onToggle(e.target.checked)}
              aria-label={`Select alert: ${alert.hostname ?? 'device'} ${alert.metric}`}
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
          <Link
            to={alertDetailLink(alert.id)}
            title="Open this alert's details"
            style={{ display: 'inline-flex', alignItems: 'baseline', gap: '0.4rem' }}
          >
            <strong>{alert.hostname}</strong>
            <span className="text-muted" style={{ fontSize: '0.85em' }}>{alert.metric}</span>
          </Link>
        </div>
        <div style={{ display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
          <Link className="btn btn-sm btn-ghost" to={alertDetailLink(alert.id)}>
            Details
          </Link>
          {onRouteHistory && (
            <button className="btn btn-sm btn-secondary" onClick={onRouteHistory}>Route history</button>
          )}
          {alert.acknowledged && alert.still_active ? (
            <Badge tone="warning" size="sm" title="Acknowledged, but the condition is still there. It clears on its own.">
              Still active
            </Badge>
          ) : null}
          {alert.acknowledged ? (
            <span style={{ color: 'var(--success)', fontSize: '0.8em' }}>
              Acknowledged{alert.acknowledged_by ? ` by ${alert.acknowledged_by}` : ''}
            </span>
          ) : (
            <BusyButton className="btn btn-sm btn-secondary" busy={isAcking} onClick={onAck}>Acknowledge</BusyButton>
          )}
        </div>
      </div>
      <div style={{ marginTop: '0.3rem', fontSize: '0.9em' }}>{alert.message}</div>
      <div className="text-muted" style={{ marginTop: '0.2rem', fontSize: '0.8em' }}>
        Created: {formatBackendDateTime(alert.created_at)}
        {occurrences > 1 && ` · Last seen: ${formatBackendDateTime(alert.last_seen_at)}`}
        {alert.cleared_at && ` · Cleared: ${formatBackendDateTime(alert.cleared_at)}`}
        {alert.rule_id ? ` · Rule #${alert.rule_id}` : ''}
      </div>
    </div>
  );
}
