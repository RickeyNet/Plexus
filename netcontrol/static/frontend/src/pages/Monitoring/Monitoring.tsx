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
const DevicesTab = lazyNamed(() => import('./DevicesTab'), 'DevicesTab');
const AlertsTab = lazyNamed(() => import('./AlertsTab'), 'AlertsTab');
const EventsTab = lazyNamed(() => import('./EventsTab'), 'EventsTab');
const SecurityTab = lazyNamed(() => import('./SecurityTab'), 'SecurityTab');
const SlaTab = lazyNamed(() => import('./SlaTab'), 'SlaTab');
const ServicesTab = lazyNamed(() => import('./ServicesTab'), 'ServicesTab');
const AvailabilityTab = lazyNamed(() => import('./AvailabilityTab'), 'AvailabilityTab');
const CapacityTab = lazyNamed(() => import('./CapacityTab'), 'CapacityTab');
const CertificatesTab = lazyNamed(() => import('./CertificatesTab'), 'CertificatesTab');
const WirelessTab = lazyNamed(() => import('./WirelessTab'), 'WirelessTab');
const ConfigureTab = lazyNamed(() => import('./ConfigureTab'), 'ConfigureTab');

type Tab =
  | 'devices'
  | 'alerts'
  | 'events'
  | 'security'
  | 'sla'
  | 'services'
  | 'availability'
  | 'capacity'
  | 'certificates'
  | 'wireless'
  | 'configure';

const BASE = '/monitoring';

// Route churn (formerly its own tab) is a filter on Alerts; the router sends
// /monitoring/routes there. Alert Rules, Suppressions, SLA Targets and OID
// Profiles live under Configure (/monitoring/configure/<sub>) together with
// the graph templates that used to be the standalone Graphs page; the router
// redirects their old paths. Configure shows when any of its sub-tabs would.
const TABS: { key: Tab; label: string; feature: string | string[] }[] = [
  { key: 'devices', label: 'Devices', feature: 'monitoring' },
  { key: 'alerts', label: 'Alerts', feature: 'monitoring' },
  { key: 'events', label: 'Events', feature: 'monitoring' },
  { key: 'security', label: 'Security', feature: 'monitoring' },
  { key: 'sla', label: 'SLA', feature: 'monitoring' },
  { key: 'services', label: 'Services', feature: 'monitoring' },
  { key: 'availability', label: 'Availability', feature: 'monitoring' },
  { key: 'capacity', label: 'Capacity', feature: 'monitoring' },
  { key: 'certificates', label: 'Certificates', feature: 'monitoring' },
  { key: 'wireless', label: 'Wireless', feature: 'monitoring' },
  { key: 'configure', label: 'Configure', feature: CONFIGURE_FEATURES },
];
const TAB_KEYS = TABS.map((t) => t.key);
// Configure and Services resolve /monitoring/<tab>/<sub> with their own usePathTab.
const NESTED: readonly Tab[] = ['configure', 'services'];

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
        text="Track CPU, memory, response time, packet loss, and interface status. Includes alerts, the syslog and SNMP trap event log, the IDS alerts of OPNsense firewalls (Security), SLA tracking, services built from hosts, interfaces and synthetic probes (with scheduled path tests), availability history and capacity planning trends. The Configure tab holds the setup behind them: alert rules, suppressions, SLA targets, custom OID profiles, and graph / host templates and graph trees."
      />

      <TabBar tabs={shownTabs} active={tab} onChange={selectTab} aria-label="Monitoring sections" />

      <Suspense fallback={<PageLoader />}>
        {tab === 'devices' && <DevicesTab />}
        {tab === 'alerts' && <AlertsTab />}
        {tab === 'events' && <EventsTab />}
        {tab === 'security' && <SecurityTab />}
        {tab === 'sla' && <SlaTab />}
        {tab === 'services' && <ServicesTab />}
        {tab === 'availability' && <AvailabilityTab />}
        {tab === 'capacity' && <CapacityTab />}
        {tab === 'certificates' && <CertificatesTab />}
        {tab === 'wireless' && <WirelessTab />}
        {tab === 'configure' && <ConfigureTab />}
      </Suspense>
    </div>
  );
}
