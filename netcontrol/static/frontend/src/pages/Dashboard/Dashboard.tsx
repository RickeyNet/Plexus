import { Suspense, lazy, useState } from 'react';
import type { ReactNode } from 'react';

import { useAuthStatus } from '@/api/auth';
import { DASHBOARD_REFRESH_MS, useDashboard } from '@/api/dashboard';
import { useTopologySources } from '@/api/meraki';
import { isHelpDismissed, setHelpDismissed } from '@/lib/helpDismissed';
import { canUseFeature, canWriteFeature } from '@/lib/tabGating';
import { useNewUi } from '@/lib/useNewUi';
import { useScrollToHash } from '@/lib/useScrollToHash';

import { useAddSource } from '@/components/AddSourceProvider-context';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { TimeRangeBar } from '@/components/TimeRangeBar';
import { AlertsSection } from './AlertsSection';
import { AvailabilityPanel } from './AvailabilityPanel';
import { ChecksPanel } from './ChecksPanel';
import { DashboardHeadline } from './DashboardHeadline';
import { DataFreshness } from './DataFreshness';
import { CriticalIssuesBanner } from './CriticalIssuesBanner';
import { dashboardLinkAccess } from './dashboardLinks';
import { ISSUE_ANCHORS, PANEL_BODY_HEIGHT, PANEL_CHROME_HEIGHT, RESPONSE_SUMMARY_HEIGHT } from './helpers';
import { DevicesPanel } from './DevicesPanel';
import { GroupHealthPanel } from './GroupHealthPanel';
import { IntegrationsSection } from './IntegrationsSection';
import { withoutAcknowledged } from './openAlerts';
import { NotSetUpCard, SetupGuideCard } from './SetupGuideCard';
import { SETUP_GUIDE_KEY, SETUP_LINKS, setupProgress } from './setupGuide';
import { HealthRollupPanel } from './SiteHealthPanel';
import { DashboardSwitcher } from './DashboardSwitcher';
import { StatRings } from './StatRings';
import { summarizeSources } from './sourceHealth';
import { TopFivePanels } from './TopDevicesPanel';
import { hasUsageData } from './topDevices';
import { useSetupGuide } from './useSetupGuide';

// Chart panels pull in echarts (~606 KB). Deferring them keeps the home page
// first paint light; each shows a skeleton until its chunk resolves.
const OverviewPanels = lazy(() =>
  import('./OverviewPanels').then((m) => ({ default: m.OverviewPanels })),
);
const BandwidthTrendPanel = lazy(() =>
  import('./BandwidthTrendPanel').then((m) => ({ default: m.BandwidthTrendPanel })),
);
const ResponseTimePanel = lazy(() =>
  import('./ResponseTimePanel').then((m) => ({ default: m.ResponseTimePanel })),
);
const TopTalkersPanel = lazy(() =>
  import('./TopTalkersPanel').then((m) => ({ default: m.TopTalkersPanel })),
);
const BackupStatusPanel = lazy(() =>
  import('./BackupStatusPanel').then((m) => ({ default: m.BackupStatusPanel })),
);
const NetworkHealthPanel = lazy(() =>
  import('./NetworkHealthPanel').then((m) => ({ default: m.NetworkHealthPanel })),
);
const EventsFeedPanel = lazy(() =>
  import('./EventsFeedPanel').then((m) => ({ default: m.EventsFeedPanel })),
);

// Stands in for a whole chart card while its chunk loads, at the card's own
// height so the page does not shift when the panel appears.
const CHART_CARD_HEIGHT = PANEL_BODY_HEIGHT + PANEL_CHROME_HEIGHT;

function PanelSkeleton({ height = CHART_CARD_HEIGHT }: { height?: number }) {
  return <div className="skeleton skeleton-card" style={{ height }} />;
}

// Two panels side by side in the new interface on wide screens (style.css
// .dashboard-pair). A panel that draws nothing leaves its partner the full
// row; the legacy interface keeps its single column (display: contents).
function PanelPair({ children }: { children: ReactNode }) {
  return <div className="dashboard-pair">{children}</div>;
}

export function Dashboard() {
  const { data, isPending, error, isRefetchError, dataUpdatedAt } = useDashboard();
  // Topology sources are behind the topology feature: users without it never
  // request them, and the banner and ring just leave them out.
  const { data: auth } = useAuthStatus();
  const canTopology = canUseFeature('topology', auth);
  const addSource = useAddSource();
  const newUi = useNewUi();
  const sourcesQuery = useTopologySources(canTopology, DASHBOARD_REFRESH_MS);
  // The ping-only hint links to the SNMP profiles for those who can assign one.
  const snmpProfilesLink =
    auth?.role === 'admin' && canUseFeature('inventory', auth) ? SETUP_LINKS.snmpProfiles : null;
  const sources = canTopology ? (sourcesQuery.data?.sources ?? []) : [];
  const setup = useSetupGuide(data, sourcesQuery.data?.sources, sourcesQuery.isPending, canTopology);
  // Hidden with the same per-browser flag store as the PageHelp intros.
  const [setupHidden, setSetupHidden] = useState(() => isHelpDismissed(SETUP_GUIDE_KEY));
  // Alerts acknowledged here: left out at once, and until the server's
  // summary (kept a few seconds) leaves them out too.
  const [acknowledged, setAcknowledged] = useState<ReadonlySet<number>>(() => new Set());
  // Count links (dashboardLinks.ts) open a panel of this page by its anchor;
  // wait until the panels that depend on the setup state are placed.
  useScrollToHash(!isPending && !Object.values(setup.panels).includes('pending'), 'smooth');
  function showSetupGuide(show: boolean) {
    setHelpDismissed(SETUP_GUIDE_KEY, !show);
    setSetupHidden(!show);
  }

  if (isPending) {
    return (
      <>
        <PageHeader title="Dashboard">{newUi && <TimeRangeBar />}</PageHeader>
        {newUi && <DashboardHeadline loading />}
        <div className="stats-grid">
          <div className="skeleton skeleton-card" />
          <div className="skeleton skeleton-card" />
          <div className="skeleton skeleton-card" />
        </div>
        <div className="section">
          <div className="skeleton skeleton-card" />
          <div className="skeleton skeleton-card" />
        </div>
      </>
    );
  }

  // A failed auto-refresh keeps the page as it was (panel filters, expanded
  // rows and scroll stay); only a first load that failed shows the error.
  if (error && !data) {
    return (
      <>
        <PageHeader title="Dashboard">{newUi && <TimeRangeBar />}</PageHeader>
        <div className="glass-card card" style={{ borderColor: 'var(--danger)' }}>
          <strong>Failed to load dashboard:</strong> {(error as Error).message}
        </div>
      </>
    );
  }

  const stats = data?.stats ?? {};
  const groups = data?.groups ?? [];
  const devices = data?.device_health ?? [];
  const {
    alerts,
    criticalCount: criticalAlertCount,
    totalCount: alertCount,
  } = withoutAcknowledged(data?.open_alerts ?? [], data?.critical_open_alerts, acknowledged, data?.monitoring?.open_alerts);
  // Absent for users without the monitoring feature.
  const topology = data?.topology;

  // The checklist waits for every step's state, so it never flashes in and
  // out, and goes away by itself once every step it shows is done.
  const setupOpen = !setup.stepsPending && !setupProgress(setup.steps).complete;
  const panels = setup.panels;
  // Panels that are not set up are not mounted (no requests, no echarts
  // chunk); the device panels share one prerequisite, polled devices, and
  // Busiest Interfaces also needs a device with SNMP data.
  const showDevicePanels = panels.overview === 'shown';
  const showInterfaceErrors = panels.bandwidth === 'shown';

  const helpBanner = (
    <PageHelp
      guide="Dashboard"
      pageKey="dashboard"
      title="Your Network at a Glance"
      text="View device status, recent alerts, backup summaries, and quick stats. The header says when the data was last updated, with Refresh to reload every panel now; it turns into a warning when the last refresh failed or the data is out of date, since the page keeps showing what it had. The Needs attention banner gathers unreachable or critical devices, interfaces down, failed backups, critical alerts, down or degraded sites, uplinks, tunnels and cloud connections reported by the integrations, topology sources whose last collection failed, was partial, is overdue or has warnings, and access points new from Meraki or not placed in the AP Planner, per site; each row's count opens the panel or page with the list, each device, alert or integration item it names opens its own detail, and one line says why the first is listed, and All clear takes its place when nothing is wrong. These rows count what is wrong right now, whether or not it raised an alert; Monitoring > Alerts repeats the device, interface and integration rows above its alert list. For devices that are down it names the cause first, with the number of devices behind it. A panel with nothing in the selected time range says so and offers the next longer range. Every inventory device is pinged at each monitoring poll; SNMP adds CPU, memory and interfaces, and SSH adds VPN tunnels and routes. A device that answers the ping but gave no SNMP health shows as Reachable, and a line under Overall Health counts the devices that answer ping only. Network Health is the share of polled devices that are healthy now (no warning, critical, unreachable or down state), with its trend over the selected time range; devices with no stored health history yet are counted apart. Site Health lists each site (devices with no site together) with the share of its polled devices that are healthy now, its trend over the selected time range and how many are flagged; the flagged count opens those devices with why each is flagged. Device Type Health does the same for each device type (Cisco IOS, FortiOS and so on). The Availability panel shows the average uptime of the inventory devices over the last 24 hours and 7 days and lists the devices that are down now: for how long, and behind which down device when the cause is another device. When none is down it lists the devices with the least uptime in the last 7 days. The Checks row counts the services down or degraded, probes down, path tests failing, devices breaching their SLA and devices with open software advisories; a tile shows once you have that kind of check. Top CPU, Top Memory and Top Interface Errors list the 5 worst devices and interfaces of the devices polled over SNMP. Active Alerts sits right under Needs attention and lists the newest 20 open alerts (the device opens its page, the message the alert), with View all for the rest in Monitoring > Alerts; Acknowledge takes an alert off the list without leaving the page. The Devices panel lists every polled device as tiles or as a table (your choice is remembered), filtered by health and group; click a column header to sort the table, and a device name or tile to open the device. Until setup is done, the Get started card lists what to set up next (connect a source, add devices, turn on polling, SNMP polling, a service credential, a backup policy, a notification channel) with a button for each; Turn on polling switches polling on in place. Hide the card and bring it back with Setup guide in the header. Administrators can connect a new source with Add source in the header or the sidebar, from any page. The Integrations section has a card for each connected Meraki, Cato, FMC, Panorama, Appgate, AWS, Azure or GCP source with how its last collection went and how many of its sites, devices, uplinks, tunnels and other links are up, degraded or down, with links to its map and its availability. Every count is a link to exactly what it counted: a health bucket of the donut or a group tile opens the Devices panel with that filter selected, a backup count lists those devices, and an integration count opens Monitoring > Availability & SLA > Integrations filtered to its source, type and state. Panels whose data is not set up yet are folded into one Not set up yet card at the bottom. The page refreshes itself every 60 seconds while its browser tab is visible. Use the dashboard switcher above to open or manage custom dashboards with your own metric panels."
    />
  );

  const responseTime = (
    <Suspense fallback={<PanelSkeleton height={CHART_CARD_HEIGHT + RESPONSE_SUMMARY_HEIGHT} />}>
      <ResponseTimePanel />
    </Suspense>
  );

  return (
    <>
      <PageHeader title="Dashboard" help={newUi ? helpBanner : undefined}>
        <DataFreshness updatedAt={dataUpdatedAt} refreshFailed={isRefetchError} />
        {setupOpen && setupHidden && (
          <button type="button" className="btn btn-sm btn-secondary" onClick={() => showSetupGuide(true)}>
            Setup guide
          </button>
        )}
        {addSource.available && (
          <button
            type="button"
            className="btn btn-sm btn-primary"
            title="Connect Meraki, Cato, a firewall manager or a cloud account"
            onClick={addSource.open}
          >
            Add source
          </button>
        )}
        <DashboardSwitcher current={null} />
        {/* The new interface keeps the range with the other header controls. */}
        {newUi && <TimeRangeBar />}
      </PageHeader>
      {!newUi && helpBanner}
      {newUi && <DashboardHeadline
          devices={devices}
          criticalAlertCount={criticalAlertCount}
          canOpenDevices={dashboardLinkAccess(auth).monitoring}
        />}
      <div className="stack">
        <CriticalIssuesBanner
          devices={devices}
          alerts={alerts}
          criticalAlertCount={criticalAlertCount}
          sources={sources}
          topology={topology}
          floorPlan={dashboardLinkAccess(auth).floorPlan}
          interfaceDownScope={data?.monitoring?.interface_down_alert_scope}
        />
        {/* What can be acted on now comes first, right under what is wrong. */}
        <div id={ISSUE_ANCHORS.alerts}>
          <AlertsSection
            alerts={alerts}
            alertCount={alertCount}
            topologyProblems={topology?.problems}
            topologyProblemCount={topology?.problem_count}
            canAcknowledge={canWriteFeature('monitoring', auth)}
            onAcknowledged={(id) => setAcknowledged((seen) => new Set(seen).add(id))}
          />
        </div>
        {setupOpen && !setupHidden && (
          <SetupGuideCard steps={setup.steps} onDismiss={() => showSetupGuide(false)} />
        )}
        {canTopology && (
          <IntegrationsSection
            // A failed request counts as no sources: the section stays out.
            sources={sourcesQuery.isPending ? undefined : (sourcesQuery.data?.sources ?? [])}
            bySource={topology?.by_source}
          />
        )}
        {/* Draws nothing until the user has a service, probe, path test, SLA result or tracked software. */}
        <ChecksPanel />
        {showDevicePanels && (
          <>
            {canUseFeature('monitoring', auth) && (
              <>
                <Suspense fallback={<PanelSkeleton />}>
                  <NetworkHealthPanel />
                </Suspense>
                <PanelPair>
                  <HealthRollupPanel by="site" />
                  <HealthRollupPanel by="device_type" />
                </PanelPair>
              </>
            )}
            <div className="dashboard-overview-grid">
              <Suspense fallback={<PanelSkeleton />}>
                <OverviewPanels devices={devices} snmpProfilesLink={snmpProfilesLink} />
              </Suspense>
              <GroupHealthPanel groups={groups} devices={devices} />
            </div>
            {/* The new interface pairs Availability with Response Time; the
                legacy one keeps Response Time under the top five lists. */}
            <PanelPair>
              <AvailabilityPanel devices={devices} />
              {newUi && responseTime}
            </PanelPair>
            {/* CPU and memory come only from SNMP; so do the interface counters of the errors card. */}
            {(showInterfaceErrors || hasUsageData(devices)) && (
              <TopFivePanels devices={devices} showErrors={showInterfaceErrors} />
            )}
            {!newUi && responseTime}
          </>
        )}
        <PanelPair>
          {/* Interface counters come only from SNMP: hidden while every device answers ping only. */}
          {panels.bandwidth === 'shown' && (
            <Suspense fallback={<PanelSkeleton />}>
              <BandwidthTrendPanel />
            </Suspense>
          )}
          {panels.talkers === 'pending' && <PanelSkeleton />}
          {panels.talkers === 'shown' && (
            <Suspense fallback={<PanelSkeleton />}>
              <TopTalkersPanel />
            </Suspense>
          )}
        </PanelPair>
        {showDevicePanels && (
          <div id={ISSUE_ANCHORS.devices}>
            <DevicesPanel devices={devices} groups={groups} />
          </div>
        )}
        <PanelPair>
          {panels.backups === 'pending' && <PanelSkeleton />}
          {panels.backups === 'shown' && (
            <div id={ISSUE_ANCHORS.backups}>
              <Suspense fallback={<PanelSkeleton />}>
                <BackupStatusPanel devices={devices} />
              </Suspense>
            </div>
          )}
          <Suspense fallback={<PanelSkeleton />}>
            <EventsFeedPanel />
          </Suspense>
        </PanelPair>
        <StatRings
          hosts={stats.total_hosts ?? 0}
          offHosts={data?.monitoring?.off_hosts}
          playbooks={stats.total_playbooks ?? 0}
          jobs={stats.total_jobs ?? 0}
          sources={canTopology && sourcesQuery.data ? summarizeSources(sources) : undefined}
          entities={topology?.entity_counts}
          access={dashboardLinkAccess(auth)}
        />
        {setup.notSetUp.length > 0 && <NotSetUpCard entries={setup.notSetUp} />}
      </div>
    </>
  );
}
