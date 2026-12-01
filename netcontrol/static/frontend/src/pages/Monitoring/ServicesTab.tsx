import { Suspense } from 'react';

import { PageLoader } from '@/components/PageLoader';
import { TabBar } from '@/components/TabBar';
import { lazyNamed } from '@/lib/lazyNamed';
import { usePathTab } from '@/lib/usePathTab';

import { SERVICE_MONITORING_TABS } from './serviceMonitoring';
import { ServiceListTab } from './ServiceListTab';

// Services, the first sub-tab, ships with the tab; Probes and Path tests are
// their own chunks, fetched when first opened.
const ProbesTab = lazyNamed(() => import('./ProbesTab'), 'ProbesTab');
const PathTestsTab = lazyNamed(() => import('./PathTestsTab'), 'PathTestsTab');

const TAB_KEYS = SERVICE_MONITORING_TABS.map((t) => t.key);

/**
 * Monitoring -> Services: services built from hosts, interfaces and probes
 * (/monitoring/services), the synthetic probes (/monitoring/services/probes)
 * and the scheduled traceroutes (/monitoring/services/path-tests).
 */
export function ServicesTab() {
  const [tab, selectTab] = usePathTab('/monitoring/services', TAB_KEYS, 'services');
  return (
    <div>
      <TabBar tabs={SERVICE_MONITORING_TABS} active={tab} onChange={selectTab} size="sm" aria-label="Service monitoring" />
      <Suspense fallback={<PageLoader />}>
        {tab === 'services' && <ServiceListTab />}
        {tab === 'probes' && <ProbesTab />}
        {tab === 'path-tests' && <PathTestsTab />}
      </Suspense>
    </div>
  );
}
