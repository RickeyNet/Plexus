import { useMemo, useState } from 'react';

import { Badge, SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import {
  MONITORING_PAGE_SIZE,
  useAcknowledgeAlert,
  useBulkAcknowledgeAlerts,
  useMonitoringAlerts,
  type MonitoringAlert,
} from '@/api/monitoring';
import { LoadingState } from '@/components/LoadingState';
import { Pager } from '@/components/Pager';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { useFilterOffset } from '@/lib/useFilterOffset';
import { useParamFilter } from '@/lib/useLinkedParam';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { severityTone, toneColor } from '@/lib/severity';
import { ALERTS_HOST_PARAM, ROUTE_CHURN, alertsFilter, parseAlertsHost } from './helpers';
import { RouteSnapshotsModal } from './RouteSnapshotsModal';

export function AlertsTab() {
  const { alert, confirm } = useDialogs();
  // A link from another page (the topology map) may open the list on one host.
  const [hostId, setHostParam] = useParamFilter(ALERTS_HOST_PARAM, parseAlertsHost);
  const [severity, setSeverity] = useState('');
  // A host's alerts open with the acknowledged ones still active in view too.
  const [ackFilter, setAckFilter] = useState<'all' | 'open' | 'ack'>(() => (hostId != null ? 'all' : 'open'));
  const [query, setQuery] = useState('');
  const [routeChurnOnly, setRouteChurnOnly] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [historyHost, setHistoryHost] = useState<{ id: number; hostname: string } | null>(null);

  // Every filter runs on the server over all alerts; it sends one page,
  // newest first. A new filter starts again on the newest page.
  const search = useDebouncedValue(query.trim());
  const filter = {
    ...alertsFilter({ ackFilter, severity, search, routeChurnOnly }),
    ...(hostId != null ? { host_id: hostId } : {}),
  };
  const [offset, setOffset] = useFilterOffset(filter);
  const alerts = useMonitoringAlerts({ ...filter, offset });
  const ackMut = useAcknowledgeAlert();
  const bulkMut = useBulkAcknowledgeAlerts();
  const pendingAcks = usePendingKeys<number>();

  const rows = useMemo(() => alerts.data?.alerts ?? [], [alerts.data]);
  const total = alerts.data?.total ?? 0;
  const unackedIds = useMemo(() => rows.filter((a) => !a.acknowledged).map((a) => a.id), [rows]);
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
      title: 'Acknowledge all alerts',
      message,
      confirmLabel: 'Acknowledge all',
      confirmVariant: 'primary',
    });
    if (ok) bulkAck(unackedIds);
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
          placeholder="Search alerts…"
          aria-label="Search alerts"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          maxLength={200}
          style={{ flex: 1, minWidth: 200 }}
        />
        <select className="form-select form-select-sm" aria-label="Filter by severity" value={severity} onChange={(e) => setSeverity(e.target.value)}>
          <option value="">All severities</option>
          <option value="critical">Critical</option>
          <option value="warning">Warning</option>
          <option value="info">Info</option>
        </select>
        <select className="form-select form-select-sm" aria-label="Filter by acknowledgement" value={ackFilter} onChange={(e) => setAckFilter(e.target.value as 'all' | 'open' | 'ack')}>
          <option value="open">Unacknowledged</option>
          <option value="ack">Acknowledged</option>
          <option value="all">All</option>
        </select>
        <button
          type="button"
          className={`btn btn-sm ${routeChurnOnly ? 'btn-primary' : 'btn-ghost'}`}
          aria-pressed={routeChurnOnly}
          onClick={() => setRouteChurnOnly((v) => !v)}
        >
          Route churn
        </button>
        {hostId != null && (
          <Badge tone="info" onClick={() => setHostParam(null)} title="Show the alerts of every host">
            Host: {rows.find((a) => a.host_id === hostId)?.hostname || `#${hostId}`} ×
          </Badge>
        )}
      </div>

      {alerts.error && !alerts.data ? (
        <QueryError what="alerts" query={alerts} />
      ) : (
        alerts.isPending && <LoadingState />
      )}
      {alerts.data && rows.length === 0 && (
        <div className="empty-state">
          {routeChurnOnly && !search
            ? 'No route churn alerts. They are generated when a route table changes between polling cycles.'
            : search
              ? 'No alert matches the search.'
              : 'No alerts'}
        </div>
      )}

      {unackedIds.length > 0 && (
        <div className="toolbar">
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
            Acknowledge All ({unackedIds.length})
          </BusyButton>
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
              aria-label={`Select alert: ${alert.hostname ?? 'host'} ${alert.metric}`}
            />
          )}
          <SeverityBadge severity={alert.severity} />
          {alert.escalated && (
            <Badge tone="danger" solid size="sm">
              Escalated
            </Badge>
          )}
          {occurrences > 1 && (
            <Badge size="sm" title={`Seen ${occurrences} times`}>
              {occurrences}x
            </Badge>
          )}
          <strong>{alert.hostname}</strong>
          <span className="text-muted" style={{ fontSize: '0.85em' }}>{alert.metric}</span>
        </div>
        <div style={{ display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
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
