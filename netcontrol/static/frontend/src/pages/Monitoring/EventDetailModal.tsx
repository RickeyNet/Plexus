import type { ReactNode } from 'react';

import { useSyslogEvent, type SyslogEvent, type SyslogEventDetail } from '@/api/monitoring';
import { SeverityBadge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DefinitionList } from '@/components/DefinitionList';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { useParamFilter, useSetParams } from '@/lib/useLinkedParam';

import { EventAlertLink, EventSender } from './EventParts';
import { EVENT_PARAM, matchActionText, parseEventId, senderInInventory, trapName } from './events';

const PRE_STYLE = { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: 0, fontSize: '0.85em' } as const;

/**
 * The detail of the event the URL names (`?event=<id>` on Monitoring >
 * Events > Syslog & traps), or nothing. `lookup`: the listed events, whose
 * row shows while the detail loads. Close drops the parameter.
 */
export function EventDetailFromUrl({ lookup }: { lookup: readonly SyslogEvent[] }) {
  const [id] = useParamFilter(EVENT_PARAM, parseEventId);
  const setParams = useSetParams();
  if (id == null) return null;
  return (
    <EventDetailModal
      key={id}
      eventId={id}
      initial={lookup.find((e) => e.id === id) ?? null}
      onClose={() => setParams({ [EVENT_PARAM]: null })}
    />
  );
}

// One received syslog message or SNMP trap: who sent it (its device page, or
// "Not in inventory"), the alert it raised and the rule, the full message,
// and its decoded fields: a message's facility, tag, program and text, a
// trap's name, OID and varbinds, and the rules it raises or clears.
function EventDetailModal({ eventId, initial, onClose }: {
  eventId: number;
  initial: SyslogEvent | null;
  onClose: () => void;
}) {
  const detail = useSyslogEvent(eventId);
  const data: SyslogEventDetail | null = detail.data ?? null;
  const e: SyslogEvent | null = data ?? initial;
  const footer = <button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>;
  const trap = e?.event_type === 'trap';
  const title = trap ? 'SNMP trap' : 'Syslog message';

  if (!e) {
    return (
      <Modal isOpen onClose={onClose} title={title} size="medium" footer={footer}>
        {detail.isError ? <QueryError what="event" query={detail} /> : <LoadingState />}
      </Modal>
    );
  }

  const rows: [string, ReactNode][] = [
    ['Received', formatBackendDateTime(e.received_at)],
    [
      'Sender',
      <span key="s">
        <EventSender hostId={e.host_id} name={e.hostname} address={e.source_ip} inInventory={senderInInventory(e)} />
        {e.hostname && e.source_ip ? <span className="text-muted"> ({e.source_ip})</span> : null}
      </span>,
    ],
    ['Severity', <SeverityBadge key="sev" severity={e.severity} />],
    ['Alert', <EventAlertLink key="a" alert={e.alert} />],
  ];
  if (!trap && (data?.facility_name || e.facility)) rows.push(['Facility', data?.facility_name || e.facility || '-']);
  if (e.transport) rows.push(['Transport', e.transport.toUpperCase()]);
  if (trap) {
    rows.push(['Trap', data?.decoded?.name || trapName(e.message) || 'Unknown trap']);
    rows.push(['Trap OID', <code key="oid">{data?.decoded?.trap_oid || e.oid || '-'}</code>]);
  } else if (data?.decoded) {
    if (data.decoded.tag) rows.push(['Tag', <code key="tag">{data.decoded.tag}</code>]);
    if (data.decoded.program) rows.push(['Program', <code key="prog">{data.decoded.program}</code>]);
    if (data.decoded.text) rows.push(['Text', data.decoded.text]);
  }

  const decoded = data?.decoded ?? null;
  return (
    <Modal isOpen onClose={onClose} title={title} size="medium" footer={footer}>
      <div className="stack">
        <DefinitionList rows={rows} label="Event" />
        <section>
          <h4 style={{ marginBottom: '0.3rem' }}>Message</h4>
          <pre style={PRE_STYLE}>{e.message || e.event_data || '-'}</pre>
        </section>
        {detail.isPending && <LoadingState />}
        {detail.isError && !data && <QueryError what="decoded event" query={detail} />}
        {data && trap && !decoded && (
          <EmptyState compact message="This trap cannot be decoded again" description="An SNMPv3 trap, or one larger than 1000 bytes, is stored without its varbinds." />
        )}
        {decoded?.varbinds && decoded.varbinds.length > 0 && (
          <section>
            <h4 style={{ marginBottom: '0.3rem' }}>Varbinds</h4>
            <DataTable compact aria-label="Trap varbinds">
              <thead><tr><th>Object</th><th>Index</th><th>Value</th></tr></thead>
              <tbody>
                {decoded.varbinds.map((v, i) => (
                  <tr key={`${v.oid}|${i}`}>
                    <td title={v.oid}>{v.name || <code>{v.oid}</code>}</td>
                    <td>{v.index || '-'}</td>
                    <td style={{ overflowWrap: 'anywhere' }}>{v.label || v.value || '-'}</td>
                  </tr>
                ))}
              </tbody>
            </DataTable>
          </section>
        )}
        {decoded && (
          <section>
            <h4 style={{ marginBottom: '0.3rem' }}>Rules</h4>
            {decoded.matches.length === 0 ? (
              <p className="text-muted" style={{ margin: 0 }}>No alert rule raises or clears on this {trap ? 'trap' : 'message'}.</p>
            ) : (
              <DataTable compact aria-label="Matching rules">
                <thead><tr><th>Rule</th><th>Does</th><th>Instance</th></tr></thead>
                <tbody>
                  {decoded.matches.map((m) => (
                    <tr key={`${m.key}|${m.action}`}>
                      <td>{m.name}{!m.enabled && <span className="text-muted"> (off)</span>}</td>
                      <td>{matchActionText(m.action)}</td>
                      <td>{m.instance || '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </DataTable>
            )}
          </section>
        )}
        {data?.raw && data.raw !== e.message && (
          <section>
            <h4 style={{ marginBottom: '0.3rem' }}>As received</h4>
            <pre style={PRE_STYLE}>{data.raw}</pre>
          </section>
        )}
      </div>
    </Modal>
  );
}
