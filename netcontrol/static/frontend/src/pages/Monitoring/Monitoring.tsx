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
const AlertViewsTab = lazyNamed(() => import('./AlertViewsTab'), 'AlertViewsTab');
const EventViewsTab = lazyNamed(() => import('./EventViewsTab'), 'EventViewsTab');
const AvailabilityViewsTab = lazyNamed(() => import('./AvailabilityViewsTab'), 'AvailabilityViewsTab');
const ServicesTab = lazyNamed(() => import('./ServicesTab'), 'ServicesTab');
const CapacityTab = lazyNamed(() => import('./CapacityTab'), 'CapacityTab');
const ConfigureTab = lazyNamed(() => import('./ConfigureTab'), 'ConfigureTab');

type Tab = 'devices' | 'alerts' | 'events' | 'availability' | 'services' | 'capacity' | 'configure';

const BASE = '/monitoring';

// Route churn (formerly its own tab) is a filter on Alerts; the router sends
// /monitoring/routes there. Configure (/monitoring/configure/<sub>) has six
// sub-tabs (configureTabs.ts): Rules (metric, syslog and trap rules and the
// vendor alert feeds, by a Kind filter), Suppressions, Not monitored, SLA Targets, OID
// Profiles and Graphs (the graph templates, host templates and graph trees
// that used to be the standalone Graphs page); the router redirects their
// old paths. Configure shows when any of its sub-tabs would.
// Wireless, Wireless clients and Certificates are sub-tabs of Devices (the old Vendor alerts
// sub-tab of Alerts is rows of its one list, its feed settings a kind of Configure > Rules),
// Security of Events, and Integrations and SLA of Availability & SLA
// (monitoringTabs.ts); the old top-level paths redirect
// (MOVED_MONITORING_PATHS).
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
const NESTED: readonly Tab[] = ['devices', 'alerts', 'events', 'availability', 'services', 'configure'];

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
        text="Devices: each device's latest poll (CPU, memory, response time, interfaces), with every down interface in one list, the wireless access points, a wireless client search and TLS certificates as sub-tabs. Alerts: what is wrong. Right now counts the devices unreachable or critical, the interfaces down and what the integrations report down or degraded at this moment, and the one list below it holds every alert: raised on inventory devices by the polls, rules, traps and syslog, on probes and path tests, and by the integrations, including Meraki, Cato, AWS, Azure, Cisco ACI faults, Cisco Catalyst SD-WAN alarms and the Cato check findings. The Source filter keeps one kind, and a vendor feed or check adds its own entries under the list. Events: the syslog messages and SNMP traps received, and the intrusion detection events of OPNsense and Cato (Security). Availability & SLA: when devices (Devices) and the sites, uplinks, tunnels and other links the integrations report (Integrations) were up or down, and the SLA figures against their targets. Services: services built from devices, interfaces and synthetic probes, with scheduled path tests. Capacity: trends projected to a threshold. Configure: the setup behind them. Rules lists the metric, syslog and trap rules and the vendor alert feeds (with Poll Now and the Cato checks' Run Check) by a Kind filter, each rule with a link to its open alerts (and the grouping rules, which put two alerts into one incident); then Suppressions, Not monitored, SLA Targets, OID Profiles and Graphs (graph templates, host templates, graph trees)."
      />

      <TabBar tabs={shownTabs} active={tab} onChange={selectTab} aria-label="Monitoring sections" />

      <Suspense fallback={<PageLoader />}>
        {tab === 'devices' && <DeviceViewsTab />}
        {tab === 'alerts' && <AlertViewsTab />}
        {tab === 'events' && <EventViewsTab />}
        {tab === 'availability' && <AvailabilityViewsTab />}
        {tab === 'services' && <ServicesTab />}
        {tab === 'capacity' && <CapacityTab />}
        {tab === 'configure' && <ConfigureTab />}
      </Suspense>
    </div>
  );
}
