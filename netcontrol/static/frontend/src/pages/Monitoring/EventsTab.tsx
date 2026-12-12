import { useId, useMemo } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { useSyslogEvents, type SyslogEvent } from '@/api/monitoring';
import { SeverityBadge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { clickableProps } from '@/lib/clickable';
import { formatBackendTimestamp } from '@/lib/datetime';
import { useParamFilter, useParamText } from '@/lib/useLinkedParam';

import { EventDetailFromUrl } from './EventDetailModal';
import { EventAlertLink, EventSender } from './EventParts';
import {
  EVENT_PARAM,
  EVENT_SEARCH_PARAM,
  EVENT_SEVERITIES,
  EVENT_SEVERITY_PARAM,
  EVENT_TYPE_PARAM,
  EVENT_TYPES,
  eventRowKey,
  parseEventSeverity,
  parseEventType,
  searchEvents,
  senderInInventory,
  trapName,
} from './events';
import { countTone } from './helpers';

// Monitoring -> Events -> Syslog & traps: the received syslog messages and
// SNMP traps, newest first. The sender links to its device page (or says it
// is not in the inventory), an event that raised an alert links to it and
// names the rule, and a row opens the full message with its decoded fields
// (`?event=<id>`). Filters live in the URL, so Back returns to the same list.
export function EventsTab() {
  const fid = useId();
  const navigate = useNavigate();
  const location = useLocation();
  const [severityParam, setSeverityParam] = useParamFilter(EVENT_SEVERITY_PARAM, parseEventSeverity);
  const [typeParam, setTypeParam] = useParamFilter(EVENT_TYPE_PARAM, parseEventType);
  const [search, setSearch] = useParamText(EVENT_SEARCH_PARAM);
  const severity = severityParam ?? '';
  const eventType = typeParam ?? 'syslog';

  const query = useSyslogEvents({
    severity: severity || undefined,
    eventType,
    limit: 500,
  });

  const data = query.data;
  const all: SyslogEvent[] = useMemo(() => (Array.isArray(data) ? data : (data?.events ?? [])), [data]);
  const items = useMemo(() => searchEvents(all, search), [all, search]);

  function openDetail(e: SyslogEvent) {
    if (typeof e.id !== 'number') return;
    const params = new URLSearchParams(location.search);
    params.set(EVENT_PARAM, String(e.id));
    void navigate({ pathname: location.pathname, search: `?${params.toString()}` });
  }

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
          <select id={`${fid}-severity`} className="form-select" value={severity} onChange={(e) => setSeverityParam(e.target.value || null)}>
            {EVENT_SEVERITIES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </div>
        <div className="form-group" style={{ marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-type`}>Type</label>
          <select id={`${fid}-type`} className="form-select" value={eventType} onChange={(e) => setTypeParam(e.target.value === 'syslog' ? null : e.target.value)}>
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
                <th>Time</th><th>Sender</th><th>Severity</th><th>{traps ? 'Trap' : 'Type'}</th><th>Message</th><th>Alert</th>
              </tr>
            </thead>
            <tbody>
              {items.map((e, i) => {
                const message = e.message || e.event_data || '';
                return (
                <tr
                  key={eventRowKey(e, i)}
                  className={typeof e.id === 'number' ? 'row-clickable' : undefined}
                  {...(typeof e.id === 'number' ? clickableProps(() => openDetail(e), { role: null }) : {})}
                >
                  <td style={{ whiteSpace: 'nowrap' }}>{formatBackendTimestamp(e.received_at)}</td>
                  <td>
                    <EventSender hostId={e.host_id} name={e.hostname} address={e.source_ip} inInventory={senderInInventory(e)} />
                  </td>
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
                  <td><EventAlertLink alert={e.alert} /></td>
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
      <EventDetailFromUrl lookup={all} />
    </div>
  );
}

