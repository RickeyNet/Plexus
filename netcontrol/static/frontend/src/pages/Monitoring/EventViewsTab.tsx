import { lazyNamed } from '@/lib/lazyNamed';

import { EventsTab } from './EventsTab';
import { EVENT_VIEWS } from './monitoringTabs';
import { MonitoringSubTabs } from './MonitoringSubTabs';

// Syslog & traps, the first sub-tab, ships with the tab; Security is its own
// chunk, fetched when first opened.
const SecurityTab = lazyNamed(() => import('./SecurityTab'), 'SecurityTab');

/**
 * Monitoring -> Events: the received syslog messages and SNMP traps
 * (/monitoring/events) and the intrusion detection events integrations read
 * (/monitoring/events/security).
 */
export function EventViewsTab() {
  return (
    <MonitoringSubTabs base="/monitoring/events" tabs={EVENT_VIEWS} aria-label="Event views">
      {(view) => (
        <>
          {view === 'syslog' && <EventsTab />}
          {view === 'security' && <SecurityTab />}
        </>
      )}
    </MonitoringSubTabs>
  );
}
