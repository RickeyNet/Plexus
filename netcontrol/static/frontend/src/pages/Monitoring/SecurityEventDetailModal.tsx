import type { ReactNode } from 'react';

import type { SecurityEvent } from '@/api/securityEvents';
import { Badge, SeverityBadge } from '@/components/Badge';
import { DefinitionList } from '@/components/DefinitionList';
import { EmptyState } from '@/components/EmptyState';
import { Modal } from '@/components/Modal';
import { formatBackendDateTime } from '@/lib/datetime';
import { useParamFilter, useSetParams } from '@/lib/useLinkedParam';

import { EventAlertLink, EventSender } from './EventParts';
import { parseEventId } from './events';
import { actionBadge, addressPort, eventDevice, SECURITY_EVENT_PARAM } from './securityEvents';

/**
 * The detail of the security event the URL names (`?event=<id>` on
 * Monitoring > Events > Security), from the page of events listed: every
 * field of the event. Close drops the parameter. `failed`: the list could
 * not be read, so the event is not known (not "not on the page").
 */
export function SecurityEventDetailFromUrl({
  events,
  loading,
  failed = false,
}: {
  events: readonly SecurityEvent[];
  loading: boolean;
  failed?: boolean;
}) {
  const [id] = useParamFilter(SECURITY_EVENT_PARAM, parseEventId);
  const setParams = useSetParams();
  if (id == null || loading) return null;
  const onClose = () => setParams({ [SECURITY_EVENT_PARAM]: null });
  const event = events.find((e) => e.id === id) ?? null;
  const footer = <button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>;
  if (!event) {
    return (
      <Modal isOpen onClose={onClose} title="Security event" size="medium" footer={footer}>
        {failed ? (
          <EmptyState compact message="The security events could not be loaded" description="Retry the list behind this dialog, then open the event again." />
        ) : (
          <EmptyState compact message="This event is not on the page listed" description="Change the window or filters, or page to it." />
        )}
      </Modal>
    );
  }
  const done = actionBadge(event.action);
  const rows: [string, ReactNode][] = [
    ['Happened', formatBackendDateTime(event.occurred_at)],
    ['Received', formatBackendDateTime(event.received_at)],
    [
      'Device',
      <EventSender
        key="d"
        hostId={event.host_id}
        name={eventDevice(event)}
        inInventory={event.in_inventory ?? event.host_id != null}
      />,
    ],
    ['Source', `${event.source_name || '-'} (${event.provider})`],
    ['Severity', <SeverityBadge key="sev" severity={event.severity} />],
    ['Action', <Badge key="act" tone={done.tone} size="sm">{done.text}</Badge>],
    ['Alert', <EventAlertLink key="a" alert={event.alert} />],
    ['Signature', event.signature || '-'],
    ['Signature id', event.signature_id != null ? String(event.signature_id) : '-'],
    ['Category', event.category || '-'],
    ['Priority', event.priority != null ? String(event.priority) : '-'],
    ['Source address', addressPort(event.src_ip, event.src_port)],
    ['Destination', addressPort(event.dest_ip, event.dest_port)],
    ['Protocol', [event.protocol, event.app_proto && event.app_proto !== 'failed' ? event.app_proto : ''].filter(Boolean).join(' / ') || '-'],
  ];
  if (event.interface) rows.push(['Interface', event.interface]);
  if (event.flow_id) rows.push(['Flow id', <code key="f">{event.flow_id}</code>]);
  return (
    <Modal isOpen onClose={onClose} title="Security event" size="medium" footer={footer}>
      <DefinitionList rows={rows} label="Security event" />
    </Modal>
  );
}
