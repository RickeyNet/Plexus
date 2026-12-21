import { useId, useMemo } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { EVENTS_PAGE_SIZE, syslogEventsExportPath, useEventVolume, useSyslogEvents, type SyslogEvent } from '@/api/monitoring';
import { SeverityBadge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Pager } from '@/components/Pager';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { clickableProps } from '@/lib/clickable';
import { formatBackendTimestamp } from '@/lib/datetime';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { useFilterOffsetParam } from '@/lib/useFilterOffset';
import { useParamFilter, useParamText, useSetParams } from '@/lib/useLinkedParam';

import { EventDetailFromUrl } from './EventDetailModal';
import { EventAlertLink, EventSender } from './EventParts';
import { EventSavedSearches } from './EventSavedSearches';
import { EventVolumeChart } from './EventVolumeChart';
import {
  EVENT_OFFSET_PARAM,
  EVENT_PARAM,
  EVENT_RANGE_PARAM,
  EVENT_RANGES,
  EVENT_SEARCH_PARAM,
  EVENT_SEVERITIES,
  EVENT_SEVERITY_PARAM,
  EVENT_SINCE_PARAM,
  EVENT_TYPE_PARAM,
  EVENT_TYPES,
  EVENT_UNTIL_PARAM,
  eventRangeFilter,
  eventRowKey,
  parseEventLocalTime,
  parseEventRange,
  parseEventSeverity,
  parseEventType,
  senderInInventory,
  trapName,
  volumeTotals,
} from './events';
import { countTone } from './helpers';

// Monitoring -> Events -> Syslog & traps: the received syslog messages and
// SNMP traps, newest first, searched and paged on the server. The sender
// links to its device page (or says it is not in the inventory), an event
// that raised an alert links to it and names the rule, and a row opens the
// full message with its decoded fields (`?event=<id>`). Filters, the time
// range and the page live in the URL, so Back returns to the same list; a
// saved search restores them. The volume chart counts the same events.
export function EventsTab() {
  const fid = useId();
  const navigate = useNavigate();
  const location = useLocation();
  const setParams = useSetParams();
  const [severityParam, setSeverityParam] = useParamFilter(EVENT_SEVERITY_PARAM, parseEventSeverity);
  const [typeParam, setTypeParam] = useParamFilter(EVENT_TYPE_PARAM, parseEventType);
  const [rangeParam] = useParamFilter(EVENT_RANGE_PARAM, parseEventRange);
  const [sinceParam] = useParamFilter(EVENT_SINCE_PARAM, parseEventLocalTime);
  const [untilParam] = useParamFilter(EVENT_UNTIL_PARAM, parseEventLocalTime);
  const [text, setText] = useParamText(EVENT_SEARCH_PARAM);
  const severity = severityParam ?? '';
  const eventType = typeParam ?? 'syslog';
  const range = rangeParam ?? '';
  const search = useDebouncedValue(text.trim());

  const filter = {
    severity: severity || undefined,
    eventType,
    q: search || undefined,
    ...eventRangeFilter(rangeParam, sinceParam, untilParam),
  };
  const [offset, setOffset] = useFilterOffsetParam(filter, EVENT_OFFSET_PARAM);
  const query = useSyslogEvents({ ...filter, offset, limit: EVENTS_PAGE_SIZE });
  const volume = useEventVolume(filter);

  const data = query.data;
  const items: SyslogEvent[] = useMemo(() => data?.events ?? [], [data]);

  function openDetail(e: SyslogEvent) {
    if (typeof e.id !== 'number') return;
    const params = new URLSearchParams(location.search);
    params.set(EVENT_PARAM, String(e.id));
    void navigate({ pathname: location.pathname, search: `?${params.toString()}` });
  }

  // The tiles count every matching event, not only this page.
  const total = data?.total ?? items.length;
  const [critCount, errCount, warnCount] = volumeTotals(volume.data);
  const typeLabel = EVENT_TYPES.find((t) => t.value === eventType)?.label ?? eventType;
  const filtered = !!severity || !!search || !!range;
  const traps = eventType === 'trap';
  const keptDays = volume.data?.retention_days;

  function setRange(next: string) {
    setParams({
      [EVENT_RANGE_PARAM]: next || null,
      [EVENT_SINCE_PARAM]: next === 'custom' ? sinceParam : null,
      [EVENT_UNTIL_PARAM]: next === 'custom' ? untilParam : null,
      [EVENT_OFFSET_PARAM]: null,
    });
  }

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
        <div className="form-group" style={{ marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-range`}>Time range</label>
          <select id={`${fid}-range`} className="form-select" value={range} onChange={(e) => setRange(e.target.value)}>
            {EVENT_RANGES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </select>
        </div>
        {range === 'custom' && (
          <>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label className="form-label" htmlFor={`${fid}-since`}>From</label>
              <input
                id={`${fid}-since`}
                type="datetime-local"
                className="form-input"
                value={sinceParam ?? ''}
                onChange={(e) => setParams({ [EVENT_SINCE_PARAM]: e.target.value || null, [EVENT_OFFSET_PARAM]: null })}
              />
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label className="form-label" htmlFor={`${fid}-until`}>To</label>
              <input
                id={`${fid}-until`}
                type="datetime-local"
                className="form-input"
                value={untilParam ?? ''}
                onChange={(e) => setParams({ [EVENT_UNTIL_PARAM]: e.target.value || null, [EVENT_OFFSET_PARAM]: null })}
              />
            </div>
          </>
        )}
        <div className="form-group" style={{ marginBottom: 0, flex: 1, minWidth: 200 }}>
          <label className="form-label" htmlFor={`${fid}-search`}>Search</label>
          <input
            id={`${fid}-search`}
            className="form-input"
            placeholder="Message, sender, OID…"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        </div>
        <a
          className="btn btn-sm btn-ghost"
          href={syslogEventsExportPath(filter)}
          download="events.csv"
          // A "last hours" window is counted from the click, not from when the page was drawn.
          onClick={(e) => { e.currentTarget.href = syslogEventsExportPath(filter); }}
          title="Download the events matching the filters (all pages, the newest 50,000) as a CSV file"
        >
          Export CSV
        </a>
        <EventSavedSearches />
      </div>

      <StatGrid compact>
        <StatTile label="Matching events" value={String(total)} hint={keptDays ? `Kept ${keptDays} days` : undefined} />
        <StatTile label="Critical+" value={String(critCount)} tone={countTone(critCount, 'danger')} />
        <StatTile label="Errors" value={String(errCount)} tone={countTone(errCount, 'danger')} />
        <StatTile label="Warnings" value={String(warnCount)} tone={countTone(warnCount, 'warning')} />
      </StatGrid>

      <EventVolumeChart volume={volume.data} />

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
            description={filtered ? 'No event matches the severity, time range and search filters.' : undefined}
          />
        )
      )}
      <Pager offset={offset} pageSize={EVENTS_PAGE_SIZE} total={total} onChange={setOffset} />
      <EventDetailFromUrl lookup={items} />
    </div>
  );
}

