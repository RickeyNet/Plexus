import { useMemo, useState } from 'react';
import { Link } from 'react-router';

import { ApiError } from '@/api/client';
import {
  type MonitoringPoll,
  useHostTransitions,
  useMonitoringAlerts,
  useSyslogEvents,
} from '@/api/deviceDetail';
import { useObjectChanges } from '@/api/objectChanges';
import { Badge, SeverityBadge } from '@/components/Badge';
import { ChangelogPanel } from '@/components/ChangelogPanel';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { SegmentedControl } from '@/components/SegmentedControl';
import { formatBackendDateTime } from '@/lib/datetime';
import { devicePath } from '@/lib/devicePath';
import { alertDetailLink } from '@/lib/healthReason';
import { actionTone } from '@/lib/objectChanges';
import { statusLabel } from '@/lib/severity';
import { useParamFilter } from '@/lib/useLinkedParam';

import { AlertCorrelationModal } from './AlertCorrelationModal';
import { pollInterfaces } from './interfaceParts';
import { KIND_LABELS, TIMELINE_KINDS, type TimelineEntry, mergeTimeline, parseTimelineKind } from './timeline';

// How many of each the Timeline reads: the device page's old Alerts (50),
// Syslog (100) and Changelog tabs, and the newest up / down changes.
const ALERT_LIMIT = 50;
const SYSLOG_LIMIT = 100;
const CHANGE_LIMIT = 50;
const STATE_LIMIT = 100;

/**
 * The device page's Timeline: alerts, syslog, record changes and up / down
 * changes in one list by time, filtered by kind (`?kind=`). An alert opens
 * its alert page and has Correlate; the Changes kind shows the paged change
 * log with every field's before and after.
 */
export function TimelineTab({ hostId, latestPoll }: { hostId: number; latestPoll: MonitoringPoll | null }) {
  const [kindParam, setKind] = useParamFilter('kind', (v) => v);
  const kind = parseTimelineKind(kindParam);
  const want = (k: string) => kind === 'all' || kind === k;
  const alerts = useMonitoringAlerts(hostId, ALERT_LIMIT, want('alert'));
  const syslog = useSyslogEvents(hostId, SYSLOG_LIMIT, want('syslog'));
  const transitions = useHostTransitions(hostId, STATE_LIMIT, want('state'));
  // The Changes kind pages the full change log below; All reads the newest.
  const changes = useObjectChanges(
    { object_type: 'host', object_id: String(hostId), limit: CHANGE_LIMIT, offset: 0 },
    kind === 'all',
  );
  const [correlateId, setCorrelateId] = useState<number | null>(null);

  const interfaceNames = useMemo(
    () => new Map(pollInterfaces(latestPoll).flatMap((i) => (i.name ? [[String(i.if_index), i.name] as const] : []))),
    [latestPoll],
  );

  // A user without the change log's feature reads the rest of the Timeline.
  const changesDenied = changes.error instanceof ApiError && changes.error.status === 403;
  const entries = useMemo(
    () =>
      mergeTimeline(
        {
          alerts: alerts.data?.alerts,
          syslog: syslog.data?.events,
          changes: changes.data?.changes,
          transitions: transitions.data?.transitions,
          interfaceNames,
        },
        kind,
      ),
    [alerts.data, syslog.data, changes.data, transitions.data, interfaceNames, kind],
  );

  const sources = [
    { kind: 'alert', what: 'the alerts of this device', query: alerts },
    { kind: 'syslog', what: 'the syslog of this device', query: syslog },
    { kind: 'state', what: 'the up / down changes of this device', query: transitions },
    ...(kind === 'all' && !changesDenied ? [{ kind: 'change', what: 'the changes of this device', query: changes }] : []),
  ].filter((s) => want(s.kind));
  const loading = sources.some((s) => s.query.isLoading);
  const failed = sources.filter((s) => s.query.isError && !s.query.data);

  const filter = (
    <SegmentedControl
      aria-label="Kind"
      options={TIMELINE_KINDS.map((k) => ({ key: k.key, label: k.label }))}
      value={kind}
      onChange={(next) => setKind(next === 'all' ? null : next)}
    />
  );

  if (kind === 'change') {
    return (
      <div className="stack stack-sm">
        {filter}
        <ChangelogPanel objectType="host" objectId={hostId} title={null} />
      </div>
    );
  }

  return (
    <div className="stack stack-sm">
      {filter}
      {failed.map((s) => (
        <QueryError key={s.kind} what={s.what} query={s.query} />
      ))}
      {loading && !entries.length ? (
        <LoadingState text="Loading the timeline…" />
      ) : !entries.length ? (
        <EmptyState compact message={kind === 'all' ? 'Nothing recorded for this device' : `No ${KIND_LABELS[kind].toLowerCase()} entries for this device`} />
      ) : (
        <DataTable compact aria-label="Timeline">
          <thead>
            <tr>
              <th>Time</th>
              <th>Kind</th>
              <th>Severity / state</th>
              <th>Event</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => (
              <TimelineRow key={e.key} entry={e} hostId={hostId} onCorrelate={setCorrelateId} />
            ))}
          </tbody>
        </DataTable>
      )}
      <AlertCorrelationModal isOpen={correlateId != null} onClose={() => setCorrelateId(null)} alertId={correlateId} />
    </div>
  );
}

function EntryBadge({ entry }: { entry: TimelineEntry }) {
  if (entry.kind === 'state') {
    const up = entry.severity === 'up';
    return (
      <Badge size="sm" tone={up ? 'success' : entry.severity === 'down' ? 'danger' : 'neutral'}>
        {statusLabel(entry.severity || 'unknown')}
      </Badge>
    );
  }
  if (entry.kind === 'change') {
    return (
      <Badge size="sm" tone={actionTone(entry.severity)}>
        {entry.severity}
      </Badge>
    );
  }
  return <SeverityBadge size="sm" severity={entry.severity} />;
}

function TimelineRow({
  entry,
  hostId,
  onCorrelate,
}: {
  entry: TimelineEntry;
  hostId: number;
  onCorrelate: (alertId: number) => void;
}) {
  const alert = entry.alert;
  let text: React.ReactNode = entry.text;
  if (alert) text = <Link to={alertDetailLink(alert.id)}>{entry.text}</Link>;
  else if (entry.interfaceName) {
    text = <Link to={devicePath(hostId, 'interfaces', { if: entry.interfaceName })}>{entry.text}</Link>;
  }
  return (
    <tr>
      <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(entry.at, '-')}</td>
      <td style={{ whiteSpace: 'nowrap' }}>{KIND_LABELS[entry.kind]}</td>
      <td>
        <EntryBadge entry={entry} />
      </td>
      <td style={{ wordBreak: 'break-word' }}>
        {text}
        {entry.detail && (
          <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
            {entry.detail}
          </div>
        )}
      </td>
      <td>
        {alert && (
          <button
            type="button"
            className="btn btn-sm btn-secondary"
            onClick={() => onCorrelate(alert.id)}
            title="View correlated deployments and config drift"
          >
            Correlate
          </button>
        )}
      </td>
    </tr>
  );
}
