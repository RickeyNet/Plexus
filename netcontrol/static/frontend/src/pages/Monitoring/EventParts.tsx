import { Link } from 'react-router';

import type { EventAlert } from '@/api/monitoring';
import { Badge } from '@/components/Badge';
import { DeviceLink } from '@/components/DeviceLink';

import { eventAlertText, NOT_IN_INVENTORY, stopActivationKey } from './events';
import { alertDetailLink } from './helpers';

const stop = (e: { stopPropagation: () => void }) => e.stopPropagation();

/**
 * Who sent an event (Monitoring > Events): the inventory device, a link to
 * its page, or the sender's name or address with a "Not in inventory" badge.
 * Clicks inside stay off the row, which opens the event's detail.
 */
export function EventSender({ hostId, name, address, inInventory }: {
  hostId: number | null | undefined;
  name?: string | null;
  address?: string | null;
  inInventory: boolean;
}) {
  if (inInventory && hostId != null) {
    return (
      <span onClick={stop} onKeyDown={stopActivationKey}>
        <DeviceLink hostId={hostId} name={name} address={address} />
      </span>
    );
  }
  return (
    <span>
      {name || address || '-'}{' '}
      <Badge tone="neutral" size="sm" title={NOT_IN_INVENTORY.title}>{NOT_IN_INVENTORY.text}</Badge>
    </span>
  );
}

/** The alert an event raised, named with its rule (`Alert #12: Interface down`); "-" for none. */
export function EventAlertLink({ alert }: { alert: EventAlert | null | undefined }) {
  if (!alert) return <span className="text-muted">-</span>;
  return (
    <Link to={alertDetailLink(alert.id)} onClick={stop} onKeyDown={stopActivationKey}>
      {eventAlertText(alert)}
    </Link>
  );
}
