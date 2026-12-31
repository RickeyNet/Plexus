import { Suspense } from 'react';

import { useAuthStatus } from '@/api/auth';
import { PageLoader } from '@/components/PageLoader';
import { TabBar } from '@/components/TabBar';
import { lazyNamed } from '@/lib/lazyNamed';
import { visibleTabs } from '@/lib/tabGating';
import { usePathTab } from '@/lib/usePathTab';

import { ConfigureRulesTab } from './ConfigureRulesTab';
import { CONFIGURE_BASE, CONFIGURE_TABS } from './configureTabs';

// Rules, the first sub-tab, ships with Configure; the others are their own
// chunks, fetched when first opened. The old sub-tabs folded into these
// (syslog rules, alert feeds, the three graph sub-tabs) redirect
// (MOVED_MONITORING_PATHS).
const SuppressionsTab = lazyNamed(() => import('./SuppressionsTab'), 'SuppressionsTab');
const NotMonitoredTab = lazyNamed(() => import('./NotMonitoredTab'), 'NotMonitoredTab');
const KindRules = lazyNamed(() => import('./KindRules'), 'KindRules');
const SlaTargetsTab = lazyNamed(() => import('./SlaTargetsTab'), 'SlaTargetsTab');
const OidProfilesTab = lazyNamed(() => import('./OidProfilesTab'), 'OidProfilesTab');
const DeviceDefinitionsTab = lazyNamed(() => import('./DeviceDefinitionsTab'), 'DeviceDefinitionsTab');
const GraphsTab = lazyNamed(() => import('./GraphsTab'), 'GraphsTab');

const TAB_KEYS = CONFIGURE_TABS.map((t) => t.key);

export function ConfigureTab() {
  const { data: auth } = useAuthStatus();
  const shownTabs = visibleTabs(CONFIGURE_TABS, auth);
  const [tab, selectTab] = usePathTab(
    CONFIGURE_BASE,
    TAB_KEYS,
    'rules',
    auth ? shownTabs.map((t) => t.key) : undefined,
  );

  return (
    <div>
      <TabBar tabs={shownTabs} active={tab} onChange={selectTab} size="sm" aria-label="Monitoring configuration" />

      <Suspense fallback={<PageLoader />}>
        {tab === 'rules' && <ConfigureRulesTab />}
        {tab === 'suppressions' && <SuppressionsTab />}
        {tab === 'not-monitored' && (
          <>
            <NotMonitoredTab />
            <KindRules />
          </>
        )}
        {tab === 'sla-targets' && <SlaTargetsTab />}
        {tab === 'oid-profiles' && <OidProfilesTab />}
        {tab === 'device-definitions' && <DeviceDefinitionsTab />}
        {tab === 'graphs' && <GraphsTab />}
      </Suspense>
    </div>
  );
}
