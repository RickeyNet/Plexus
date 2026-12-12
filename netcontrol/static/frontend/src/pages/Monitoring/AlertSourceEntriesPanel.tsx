import { CatoEgressPanel } from './CatoEgressPanel';
import { CatoSharedHostPanel } from './CatoSharedHostPanel';
import { MerakiAlertsPanel } from './MerakiAlertsPanel';
import { VendorAlertsPanel } from './VendorAlertsPanel';
import type { AlertSourceEntries } from './helpers';

/**
 * Under the Alerts list while a vendor feed or a Cato check is its Source:
 * that source's own entries (``alertSourceEntries``), which hold what the
 * alert rows do not: a feed's info and muted alerts and how Plexus alerted
 * on each, a check's findings with their cloud rule. What used to be the
 * Vendor alerts sub-tab, one source at a time.
 */
export function AlertSourceEntriesPanel({ entries }: { entries: AlertSourceEntries }) {
  if (entries.kind === 'meraki') return <MerakiAlertsPanel />;
  if (entries.kind === 'vendor') return <VendorAlertsPanel provider={entries.provider} />;
  return entries.check === 'cato-egress' ? <CatoEgressPanel /> : <CatoSharedHostPanel />;
}
