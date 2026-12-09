import { lazyNamed } from '@/lib/lazyNamed';

import { AvailabilityTab } from './AvailabilityTab';
import { AVAILABILITY_VIEWS } from './monitoringTabs';
import { MonitoringSubTabs } from './MonitoringSubTabs';

// Availability, the first sub-tab, ships with the tab; SLA is its own chunk,
// fetched when first opened.
const SlaTab = lazyNamed(() => import('./SlaTab'), 'SlaTab');

/**
 * Monitoring -> Availability & SLA: the up and down history of the polled
 * hosts and the integrations (/monitoring/availability) and the SLA figures
 * against their targets (/monitoring/availability/sla).
 */
export function AvailabilityViewsTab() {
  return (
    <MonitoringSubTabs base="/monitoring/availability" tabs={AVAILABILITY_VIEWS} aria-label="Availability and SLA views">
      {(view) => (
        <>
          {view === 'availability' && <AvailabilityTab />}
          {view === 'sla' && <SlaTab />}
        </>
      )}
    </MonitoringSubTabs>
  );
}
