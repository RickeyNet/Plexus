import { Suspense } from 'react';

import { useAuthStatus } from '@/api/auth';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { PageLoader } from '@/components/PageLoader';
import { TabBar } from '@/components/TabBar';
import { lazyNamed } from '@/lib/lazyNamed';
import { visibleTabs } from '@/lib/tabGating';
import { usePathTab } from '@/lib/usePathTab';

import { CONFIGURE_FEATURES } from './configureTabs';

// Each tab is its own chunk, fetched when the tab is first opened.
const DeviceViewsTab = lazyNamed(() => import('./DeviceViewsTab'), 'DeviceViewsTab');
const AlertsTab = lazyNamed(() => import('./AlertsTab'), 'AlertsTab');
const EventViewsTab = lazyNamed(() => import('./EventViewsTab'), 'EventViewsTab');
const AvailabilityViewsTab = lazyNamed(() => import('./AvailabilityViewsTab'), 'AvailabilityViewsTab');
const ServicesTab = lazyNamed(() => import('./ServicesTab'), 'ServicesTab');
const CapacityTab = lazyNamed(() => import('./CapacityTab'), 'CapacityTab');
const ConfigureTab = lazyNamed(() => import('./ConfigureTab'), 'ConfigureTab');

type Tab = 'devices' | 'alerts' | 'events' | 'availability' | 'services' | 'capacity' | 'configure';

const BASE = '/monitoring';

// Route churn (formerly its own tab) is a filter on Alerts; the router sends
// /monitoring/routes there. Alert Rules, Suppressions, SLA Targets and OID
// Profiles live under Configure (/monitoring/configure/<sub>) together with
// the graph templates that used to be the standalone Graphs page; the router
// redirects their old paths. Configure shows when any of its sub-tabs would.
// Wireless and Certificates are sub-tabs of Devices, Security of Events and
// SLA of Availability & SLA (monitoringTabs.ts); their old top-level paths
// redirect (MOVED_MONITORING_PATHS).
const TABS: { key: Tab; label: string; feature: string | string[] }[] = [
  { key: 'devices', label: 'Devices', feature: 'monitoring' },
  { key: 'alerts', label: 'Alerts', feature: 'monitoring' },
  { key: 'events', label: 'Events', feature: 'monitoring' },
  { key: 'availability', label: 'Availability & SLA', feature: 'monitoring' },
  { key: 'services', label: 'Services', feature: 'monitoring' },
  { key: 'capacity', label: 'Capacity', feature: 'monitoring' },
  { key: 'configure', label: 'Configure', feature: CONFIGURE_FEATURES },
];
const TAB_KEYS = TABS.map((t) => t.key);
// These resolve /monitoring/<tab>/<sub> with their own usePathTab. Devices is
// also the default tab: /monitoring shows its first sub-tab.
const NESTED: readonly Tab[] = ['devices', 'events', 'availability', 'services', 'configure'];

export function Monitoring() {
  const { data: auth } = useAuthStatus();
  const shownTabs = visibleTabs(TABS, auth);
  const [tab, selectTab] = usePathTab(
    BASE,
    TAB_KEYS,
    'devices',
    auth ? shownTabs.map((t) => t.key) : undefined,
    NESTED,
  );

  return (
    <div className="page">
      <PageHeader title="Monitoring" />

      <PageHelp
        guide="Monitoring"
        pageKey="monitoring"
        title="Real-Time Device Monitoring"
        text="Devices: each host's latest poll (CPU, memory, response time, interfaces), with the wireless access points and TLS certificates as sub-tabs. Alerts: the alerts raised on inventory hosts by the polls, rules and integrations. Events: the syslog messages and SNMP traps received, and the intrusion detection events of OPNsense and Cato (Security). Availability & SLA: when hosts and integration entities were up or down, and the SLA figures against their targets. Services: services built from hosts, interfaces and synthetic probes, with scheduled path tests. Capacity: trends projected to a threshold. Configure: the setup behind them (alert rules, suppressions, syslog rules, SLA targets, OID profiles, graph and host templates, graph trees)."
      />

      <TabBar tabs={shownTabs} active={tab} onChange={selectTab} aria-label="Monitoring sections" />

      <Suspense fallback={<PageLoader />}>
        {tab === 'devices' && <DeviceViewsTab />}
        {tab === 'alerts' && <AlertsTab />}
        {tab === 'events' && <EventViewsTab />}
        {tab === 'availability' && <AvailabilityViewsTab />}
        {tab === 'services' && <ServicesTab />}
        {tab === 'capacity' && <CapacityTab />}
        {tab === 'configure' && <ConfigureTab />}
      </Suspense>
    </div>
  );
}
