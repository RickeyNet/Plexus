import { useId, useMemo, useState } from 'react';

import { useSyslogEvents, type SyslogEvent } from '@/api/monitoring';
import { SeverityBadge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { formatBackendTimestamp } from '@/lib/datetime';

import { EVENT_TYPES, eventHostLabel, eventRowKey, trapName } from './events';
import { countTone } from './helpers';

const SEVERITIES = [
  { value: '', label: 'All severities' },
  { value: 'emergency', label: 'Emergency' },
  { value: 'alert', label: 'Alert' },
  { value: 'critical', label: 'Critical' },
  { value: 'error', label: 'Error' },
  { value: 'warning', label: 'Warning' },
  { value: 'notice', label: 'Notice' },
  { value: 'info', label: 'Info' },
  { value: 'debug', label: 'Debug' },
];

export function EventsTab() {
  const fid = useId();
  const [severity, setSeverity] = useState('');
  const [eventType, setEventType] = useState('syslog');
  const [search, setSearch] = useState('');

  const query = useSyslogEvents({
    severity: severity || undefined,
    eventType,
    limit: 500,
  });

  const data = query.data;
  const items: SyslogEvent[] = useMemo(() => {
    const list = Array.isArray(data) ? data : (data?.events ?? []);
    if (!search) return list;
    const q = search.toLowerCase();
    return list.filter((e) =>
      [e.hostname, e.source_ip, e.message, e.event_type, e.severity, e.event_data, e.oid]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(q)),
    );
  }, [data, search]);

  const total = items.length;
  const critCount = items.filter((e) => ['emergency', 'alert', 'critical'].includes(e.severity || '')).length;
  const errCount = items.filter((e) => e.severity === 'error').length;
  const warnCount = items.filter((e) => e.severity === 'warning').length;
  const typeLabel = EVENT_TYPES.find((t) => t.value === eventType)?.label ?? eventType;
  const filtered = !!severity || !!search;
  const traps = eventType === 'trap';

  return (
    <div>
      <div className="toolbar" style={{ alignItems: 'flex-end' }}>
        <div className="form-group" style={{ marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-severity`}>Severity</label>
          <select id={`${fid}-severity`} className="form-select" value={severity} onChange={(e) => setSeverity(e.target.value)}>
            {SEVERITIES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </div>
        <div className="form-group" style={{ marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-type`}>Type</label>
          <select id={`${fid}-type`} className="form-select" value={eventType} onChange={(e) => setEventType(e.target.value)}>
            {EVENT_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
          </select>
        </div>
        <div className="form-group" style={{ marginBottom: 0, flex: 1, minWidth: 200 }}>
          <label className="form-label" htmlFor={`${fid}-search`}>Search</label>
          <input id={`${fid}-search`} className="form-input" placeholder="Filter…" value={search} onChange={(e) => setSearch(e.target.value)} />
        </div>
      </div>

      <StatGrid compact>
        <StatTile label="Total Events" value={String(total)} />
        <StatTile label="Critical+" value={String(critCount)} tone={countTone(critCount, 'danger')} />
        <StatTile label="Errors" value={String(errCount)} tone={countTone(errCount, 'danger')} />
        <StatTile label="Warnings" value={String(warnCount)} tone={countTone(warnCount, 'warning')} />
      </StatGrid>

      {query.error && !query.data ? (
        <QueryError what="events" query={query} />
      ) : (
        query.isPending && <LoadingState />
      )}
      {query.data && (
        items.length ? (
          <table className="data-table">
            <thead>
              <tr>
                <th>Time</th><th>Host</th><th>Severity</th><th>{traps ? 'Trap' : 'Type'}</th><th>Message</th>
              </tr>
            </thead>
            <tbody>
              {items.map((e, i) => {
                const message = e.message || e.event_data || '';
                return (
                <tr key={eventRowKey(e, i)}>
                  <td style={{ whiteSpace: 'nowrap' }}>{formatBackendTimestamp(e.received_at)}</td>
                  <td>{eventHostLabel(e)}</td>
                  <td><SeverityBadge severity={e.severity} /></td>
                  {traps ? (
                    <td title={e.oid || undefined}>
                      {trapName(e.message) || <code style={{ fontSize: '0.85em' }}>{e.oid || '-'}</code>}
                    </td>
                  ) : (
                    <td>{e.event_type || '-'}</td>
                  )}
                  <td
                    title={message || undefined}
                    style={{ maxWidth: 400, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                  >
                    {message || '-'}
                  </td>
                </tr>
                );
              })}
            </tbody>
          </table>
        ) : (
          <EmptyState
            message={`No ${typeLabel} events found.`}
            description={filtered ? 'No event matches the severity and search filters.' : undefined}
          />
        )
      )}
    </div>
  );
}

