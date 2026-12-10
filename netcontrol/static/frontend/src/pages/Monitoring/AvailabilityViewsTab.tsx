import { Navigate, useLocation } from 'react-router';

import { lazyNamed } from '@/lib/lazyNamed';
import { legacyIntegrationsLink } from '@/pages/Dashboard/sourceHealth';

import { AvailabilityTab } from './AvailabilityTab';
import { AVAILABILITY_BASE, AVAILABILITY_VIEWS } from './monitoringTabs';
import { MonitoringSubTabs } from './MonitoringSubTabs';

// Devices, the first sub-tab, ships with the tab; Integrations and SLA are
// their own chunks, fetched when first opened.
const TopologyAvailabilityPanel = lazyNamed(() => import('./TopologyAvailabilityPanel'), 'TopologyAvailabilityPanel');
const SlaTab = lazyNamed(() => import('./SlaTab'), 'SlaTab');

/**
 * Monitoring -> Availability & SLA: when the inventory devices were up or
 * down (/monitoring/availability), when what the integrations report was
 * (/monitoring/availability/integrations), and the SLA figures against their
 * targets (/monitoring/availability/sla).
 */
export function AvailabilityViewsTab() {
  // The integrations used to sit below the devices at /monitoring/availability:
  // an old link to them (`?source=`, `?type=`, `?state=`, `#topology-availability`)
  // opens the Integrations sub-tab, its filters kept.
  const legacy = legacyIntegrationsLink(useLocation());
  if (legacy) return <Navigate to={legacy} replace />;

  return (
    <MonitoringSubTabs base={AVAILABILITY_BASE} tabs={AVAILABILITY_VIEWS} aria-label="Availability and SLA views">
      {(view) => (
        <>
          {view === 'devices' && <AvailabilityTab />}
          {view === 'integrations' && <TopologyAvailabilityPanel />}
          {view === 'sla' && <SlaTab />}
        </>
      )}
    </MonitoringSubTabs>
  );
}
