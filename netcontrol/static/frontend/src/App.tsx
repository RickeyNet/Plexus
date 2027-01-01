import { Fragment, lazy, Suspense, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Link, Navigate, Route, Routes, useLocation } from 'react-router';

import { authStatusQueryOptions, useAuthStatus } from '@/api/auth';
import { resetSessionExpiryFlag, setSessionExpiredHandler } from '@/api/client';
import { ChangePasswordModal } from '@/components/ChangePasswordModal';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { FixNotice, FixResultNotices } from '@/components/FixNotice';
import { HeaderSearch } from '@/components/HeaderSearch';
import { PageLoader } from '@/components/PageLoader';
import { PathRedirect } from '@/components/PathRedirect';
import { RequireFeature } from '@/components/RequireFeature';
import { StarfieldCanvas } from '@/components/StarfieldCanvas';
import { IdleTimeoutWatcher } from '@/components/IdleTimeoutWatcher';
import { Sidebar } from '@/components/Sidebar';
import { TimeRangeBar } from '@/components/TimeRangeBar';
import { TopBar } from '@/components/TopBar';
import { hasTimeRange } from '@/lib/timeRangeMap';
import { UpdateBanner } from '@/components/UpdateBanner';
import { UserMenu } from '@/components/UserMenu';
import { breadcrumbTrail } from '@/lib/breadcrumbs';
import { DEVICE_ROUTE } from '@/lib/devicePath';
import { pageLoaders } from '@/lib/pageLoaders';
import { clearSessionCaches } from '@/lib/queryClient';
import { canUseFeature } from '@/lib/tabGating';
import { useNewUi } from '@/lib/useNewUi';
import { Login } from '@/pages/Login/Login';
import { MOVED_MONITORING_PATHS } from '@/pages/Monitoring/monitoringTabs';
import { clearPollProgress } from '@/pages/Monitoring/pollNowStore';

// Route-level code splitting: each page becomes its own chunk so the initial
// bundle no longer pulls in vis-network (Topology), echarts (Dashboard tiles),
// and codemirror (Jobs/Configuration editors) up front. The import() thunks
// live in pageLoaders so the sidebar can prefetch the exact same chunk on
// hover; here we just reshape each named export into { default } for lazy().
const AlertDetail = lazy(() => pageLoaders.alertDetail().then(m => ({ default: m.AlertDetail })));
const IncidentDetail = lazy(() => pageLoaders.incidentDetail().then(m => ({ default: m.IncidentDetail })));
const Compliance = lazy(() => pageLoaders.compliance().then(m => ({ default: m.Compliance })));
const Configuration = lazy(() => pageLoaders.configuration().then(m => ({ default: m.Configuration })));
const CustomDashboards = lazy(() => pageLoaders.customDashboards().then(m => ({ default: m.CustomDashboards })));
const Dashboard = lazy(() => pageLoaders.dashboard().then(m => ({ default: m.Dashboard })));
const DashboardViewer = lazy(() => pageLoaders.dashboardViewer().then(m => ({ default: m.DashboardViewer })));
const DeviceDetail = lazy(() => pageLoaders.deviceDetail().then(m => ({ default: m.DeviceDetail })));
const Federation = lazy(() => pageLoaders.federation().then(m => ({ default: m.Federation })));
const FloorPlan = lazy(() => pageLoaders.floorPlan().then(m => ({ default: m.FloorPlan })));
const ChangeManagement = lazy(() => pageLoaders.changeManagement().then(m => ({ default: m.ChangeManagement })));
const CloudVisibility = lazy(() => pageLoaders.cloudVisibility().then(m => ({ default: m.CloudVisibility })));
const Inventory = lazy(() => pageLoaders.inventory().then(m => ({ default: m.Inventory })));
const Ipam = lazy(() => pageLoaders.ipam().then(m => ({ default: m.Ipam })));
const Routing = lazy(() => pageLoaders.routing().then(m => ({ default: m.Routing })));
const Circuits = lazy(() => pageLoaders.circuits().then(m => ({ default: m.Circuits })));
const Help = lazy(() => pageLoaders.help().then(m => ({ default: m.Help })));
const Dcim = lazy(() => pageLoaders.dcim().then(m => ({ default: m.Dcim })));
const Hardware = lazy(() => pageLoaders.hardware().then(m => ({ default: m.Hardware })));
const Sync = lazy(() => pageLoaders.sync().then(m => ({ default: m.Sync })));
const Software = lazy(() => pageLoaders.software().then(m => ({ default: m.Software })));
const Jobs = lazy(() => pageLoaders.jobs().then(m => ({ default: m.Jobs })));
const Lab = lazy(() => pageLoaders.lab().then(m => ({ default: m.Lab })));
const TopLists = lazy(() => pageLoaders.topLists().then(m => ({ default: m.TopLists })));
const MetricCompare = lazy(() => pageLoaders.metricCompare().then(m => ({ default: m.MetricCompare })));
const Monitoring = lazy(() => pageLoaders.monitoring().then(m => ({ default: m.Monitoring })));
const NetworkTools = lazy(() => pageLoaders.networkTools().then(m => ({ default: m.NetworkTools })));
const PluginPage = lazy(() => pageLoaders.pluginPage().then(m => ({ default: m.PluginPage })));
const Reports = lazy(() => pageLoaders.reports().then(m => ({ default: m.Reports })));
const Settings = lazy(() => pageLoaders.settings().then(m => ({ default: m.Settings })));
const Topology = lazy(() => pageLoaders.topology().then(m => ({ default: m.Topology })));
const Virtualization = lazy(() => pageLoaders.virtualization().then(m => ({ default: m.Virtualization })));
const Organization = lazy(() => pageLoaders.organization().then(m => ({ default: m.Organization })));

// New interface: form pages sit in a centred column at most 1280px wide
// (style.css, "Page area"); the Dashboard (`/`), tables, maps and canvases
// stay full width.
const NARROW_PAGE_PREFIXES = ['/dashboards', '/settings', '/help', '/credentials'];
function pageWidth(pathname: string): 'narrow' | 'full' {
  return NARROW_PAGE_PREFIXES.some((p) => pathname === p || pathname.startsWith(p + '/')) ? 'narrow' : 'full';
}

function Breadcrumb() {
  const { pathname } = useLocation();
  const trail = breadcrumbTrail(pathname);
  return (
    <nav className="breadcrumb-bar" aria-label="Breadcrumb">
      <Link
        to="/"
        className="breadcrumb-home"
        aria-label="Dashboard"
        title="Dashboard"
        aria-current={pathname === '/' ? 'page' : undefined}
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
          <polyline points="9 22 9 12 15 12 15 22" />
        </svg>
      </Link>
      {trail.map((crumb, i) => (
        <Fragment key={crumb.label}>
          <span className="breadcrumb-sep" aria-hidden="true">›</span>
          {crumb.to ? (
            <Link to={crumb.to}>{crumb.label}</Link>
          ) : (
            <span aria-current={i === trail.length - 1 ? 'page' : undefined}>{crumb.label}</span>
          )}
        </Fragment>
      ))}
    </nav>
  );
}

// Pages whose queries read useTimeRange(): the overview dashboard, custom
// dashboards, device detail and Network Tools' Traffic Analysis tab.
// Monitoring tabs poll on their own schedule (Capacity has its own 30-365d
// history selector), so the bar is not shown there.
function MetricTimeRangeBar() {
  const { pathname } = useLocation();
  if (!hasTimeRange(pathname)) return null;
  return <TimeRangeBar />;
}

export function App() {
  const qc = useQueryClient();
  const { data: auth, isLoading } = useAuthStatus();
  const { pathname } = useLocation();
  const newUi = useNewUi();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [userMenuOpen, setUserMenuOpen] = useState(false);

  // Wire the api-client 401 handler so any expired session bumps the user
  // back to the login screen without a hard navigation away from the SPA.
  useEffect(() => {
    setSessionExpiredHandler(() => {
      qc.invalidateQueries({ queryKey: ['auth', 'status'] });
    });
    return () => setSessionExpiredHandler(null);
  }, [qc]);

  // Reset the 401 latch only on the unauthenticated→authenticated transition
  // (i.e. fresh login). Resetting on every authenticated render causes a
  // re-render storm when a feature-gated endpoint legitimately returns 401
  // for reasons other than session expiry - the latch resets, the next poll
  // re-trips it, and we churn forever.
  const wasAuthedRef = useRef(false);
  useEffect(() => {
    const isAuthed = !!auth?.authenticated;
    if (isAuthed && !wasAuthedRef.current) resetSessionExpiryFlag();
    wasAuthedRef.current = isAuthed;
  }, [auth?.authenticated]);

  // Who the last status says is signed in: null for nobody, undefined before
  // the first status.
  const signedInAs = auth ? (auth.authenticated ? (auth.username ?? '') : null) : undefined;
  const lastSignedInAs = useRef<string | null | undefined>(undefined);
  useEffect(() => {
    if (signedInAs === undefined) return;
    const before = lastSignedInAs.current;
    lastSignedInAs.current = signedInAs;
    // Every sign-out (menu, idle timeout, expired session) ends here, and so
    // does a load with no session and a sign-in as someone else in another
    // tab: drop what the last user's session left in this one.
    if (signedInAs === null || (before != null && before !== signedInAs)) {
      clearPollProgress();
      clearSessionCaches(qc, authStatusQueryOptions.queryKey);
    }
  }, [signedInAs, qc]);

  // While the initial auth check is in flight, render nothing - the bundled
  // styles already paint the space-depth background, and a flash-of-login is
  // worse than a blank moment for an authenticated reload.
  if (isLoading) {
    return (
      <div className="app-container">
        <AppBackground />
      </div>
    );
  }

  if (!auth?.authenticated) {
    return <Login allowRegister={auth?.allow_self_register === true} sso={auth?.sso} />;
  }

  const username = auth.display_name ?? auth.username ?? 'admin';
  const mustChangePassword = !!auth.must_change_password;

  return (
    <div className="app-container">
      <AppBackground />

      {newUi ? (
        <TopBar username={username} onOpenUserMenu={() => setUserMenuOpen(true)} />
      ) : (
        <>
          <button
            className="hamburger-btn"
            aria-label="Toggle navigation"
            onClick={() => setMobileOpen((v) => !v)}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <line x1="3" y1="6" x2="21" y2="6" />
              <line x1="3" y1="12" x2="21" y2="12" />
              <line x1="3" y1="18" x2="21" y2="18" />
            </svg>
          </button>
          <div
            className={`sidebar-backdrop${mobileOpen ? ' visible' : ''}`}
            onClick={() => setMobileOpen(false)}
          />

          <Sidebar
            username={username}
            mobileOpen={mobileOpen}
            onMobileClose={() => setMobileOpen(false)}
            onOpenUserMenu={() => setUserMenuOpen(true)}
          />
        </>
      )}

      <main className="main-content" data-page-width={newUi ? pageWidth(pathname) : undefined}>
        {/* One band: where you are on the left, the metric range on the right. */}
        {/* The new Dashboard puts its range in its own header bar. */}
        <div className="shell-topbar">
          <Breadcrumb />
          {!newUi && <HeaderSearch />}
          {!(newUi && pathname === '/') && <MetricTimeRangeBar />}
        </div>
        <UpdateBanner />
        {!mustChangePassword && canUseFeature('jobs', auth) && <FixResultNotices />}
        {!mustChangePassword && pathname !== '/approvals' && canUseFeature('jobs', auth) &&
          canUseFeature('jobs.approve', auth) && <FixNotice />}
        <ErrorBoundary resetKey={pathname}>
        <Suspense fallback={<PageLoader />}>
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/dashboards" element={<CustomDashboards />} />
          <Route path="/dashboards/:id" element={<DashboardViewer />} />
          <Route path={DEVICE_ROUTE} element={<DeviceDetail />} />
          <Route path="/lab" element={<Lab />} />
          <Route path="/metric-compare" element={<MetricCompare />} />
          <Route path="/top-lists" element={<RequireFeature feature="dashboard" title="Top lists"><TopLists /></RequireFeature>} />
          {/* Network Tools: MAC Tracking (default) and Traffic Analysis tabs.
              Their old standalone paths redirect to the matching tab. */}
          {/* Network Tools: /network-tools/<tab>, and /network-tools/traffic/<view>
              for Traffic Analysis's sub-tabs. */}
          <Route path="/network-tools/:tab?/:sub?" element={<NetworkTools />} />
          <Route path="/mac-tracking" element={<Navigate to="/network-tools" replace />} />
          <Route path="/traffic-analysis" element={<Navigate to="/network-tools/traffic" replace />} />
          <Route path="/federation" element={<Federation />} />
          <Route path="/floor-plan/:tab?" element={<FloorPlan />} />
          <Route path="/inventory" element={<Inventory />} />
          <Route path="/hardware/:tab?" element={<Hardware />} />
          <Route path="/ipam/:tab?" element={<Ipam />} />
          <Route path="/virtualization/:tab?" element={<Virtualization />} />
          <Route path="/organization/:tab?" element={<Organization />} />
          <Route path="/routing/:tab?" element={<Routing />} />
          <Route path="/circuits/:tab?" element={<Circuits />} />
          <Route path="/dcim/:tab?" element={<Dcim />} />
          <Route path="/sync/:tab?" element={<Sync />} />
          {/* Software: one page renders the Versions and Upgrades tabs.
              /upgrades is the upgrade tool's old path (it was a Delegator
              tab); bookmarks to it are sent to the Upgrades tab. */}
          <Route path="/software/:tab?" element={<Software />} />
          <Route path="/upgrades" element={<Navigate to="/software/upgrades" replace />} />
          {/* Tabbed pages: /page is the default tab, /page/<tab> the others. */}
          <Route path="/compliance/:tab?" element={<Compliance />} />
          {/* Configuration: /configuration/backups/<sub> for the Backups tab's own tabs. */}
          <Route path="/configuration/:tab?/:sub?" element={<Configuration />} />
          <Route path="/change-management/:tab?" element={<ChangeManagement />} />
          <Route path="/reports/:tab?" element={<Reports />} />
          {/* Retired standalone pages, now tabs of the pages above. */}
          <Route path="/audit" element={<Navigate to="/compliance/audit" replace />} />
          <Route path="/risk-analysis" element={<Navigate to="/change-management" replace />} />
          <Route path="/deployments" element={<Navigate to="/change-management/deployments" replace />} />
          <Route path="/maintenance-windows" element={<Navigate to="/change-management/maintenance" replace />} />
          <Route path="/graph-templates" element={<PathRedirect to="/monitoring/configure/graphs#graph-templates" />} />
          {/* Config Search is the Backups tab's Devices view now. */}
          <Route path="/configuration/search" element={<Navigate to="/configuration/backups" replace />} />
          {/* Delegator: one page renders all its tabs. The legacy paths
              (/jobs, /playbooks, /templates) point at Jobs too so old deep
              links keep working - Jobs.tsx maps them to the right tab. */}
          <Route path="/assignments" element={<Jobs />} />
          <Route path="/saved-jobs" element={<Jobs />} />
          <Route path="/job-schedules/:scheduleId?" element={<Jobs />} />
          <Route path="/job-workflows" element={<Jobs />} />
          <Route path="/job-workflows/runs/:runId" element={<Jobs />} />
          <Route path="/approvals" element={<Jobs />} />
          <Route path="/show-commands" element={<Jobs />} />
          <Route path="/diagnosis" element={<Jobs />} />
          <Route path="/fixes" element={<Jobs />} />
          <Route path="/tasks" element={<Jobs />} />
          <Route path="/instructions" element={<Jobs />} />
          {/* Credentials and secret variables moved to Settings > Authentication. */}
          <Route path="/credentials" element={<Navigate to="/settings/auth" replace />} />
          <Route path="/jobs" element={<Jobs />} />
          <Route path="/playbooks" element={<Jobs />} />
          <Route path="/templates" element={<Jobs />} />
          {/* Monitoring: /monitoring/<tab>, and /monitoring/<tab>/<sub> for the
              sub-tabs of Devices, Alerts, Events, Availability & SLA, Services and Configure. */}
          <Route path="/monitoring/:tab?/:sub?" element={<Monitoring />} />
          {/* One alert's detail page; its static prefix outranks /monitoring/:tab?/:sub?. */}
          <Route path="/monitoring/alerts/:alertId" element={<AlertDetail />} />
          {/* One incident's page (alerts of one event grouped); also outranks /monitoring/:tab?/:sub?. */}
          <Route path="/monitoring/incidents/:incidentId" element={<IncidentDetail />} />
          {/* Route Churn is now a filter on the Alerts tab. */}
          <Route path="/monitoring/routes" element={<Navigate to="/monitoring/alerts" replace />} />
          {/* Configuration tabs that moved under Configure. Rules is
              Configure's default sub-tab, so it lands on /monitoring/configure. */}
          <Route path="/monitoring/rules" element={<Navigate to="/monitoring/configure" replace />} />
          <Route path="/monitoring/suppressions" element={<Navigate to="/monitoring/configure/suppressions" replace />} />
          <Route path="/monitoring/oid-profiles" element={<Navigate to="/monitoring/configure/oid-profiles" replace />} />
          {/* Views that became sub-tabs: Wireless and Certificates under Devices,
              Security under Events, SLA under Availability & SLA; the old Vendor
              alerts sub-tab (a static path: it outranks the alert detail page)
              goes to the one Alerts list; Configure's old Syslog Rules and Alert
              Feeds sub-tabs go to a Kind of Rules, its graph sub-tabs to Graphs. The query
              string and hash of an old link are kept. (An old link to the
              integrations of Availability, /monitoring/availability?source=...,
              is sent on by AvailabilityViewsTab: the path alone does not tell.) */}
          {MOVED_MONITORING_PATHS.map(({ from, to }) => (
            <Route key={from} path={from} element={<PathRedirect to={to} />} />
          ))}
          <Route path="/cloud-visibility/:tab?" element={<CloudVisibility />} />
          {/* Topology: the map. Its old Reachability and Summarize tabs are Network Tools tabs now. */}
          <Route path="/topology" element={<Topology />} />
          <Route path="/topology/reachability" element={<Navigate to="/network-tools/reachability" replace />} />
          <Route path="/topology/summarize" element={<Navigate to="/network-tools/summarize" replace />} />
          <Route path="/settings/:tab?/:sub?" element={<Settings />} />
          {/* Help: the user guides; /help is the front page, /help/<page> a guide. */}
          <Route path="/help/:page?" element={<Help />} />
          {/* Declarative pages of plugins (docs/plugin-development.md). */}
          <Route path="/plugins/:name/:pageId" element={<PluginPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
        </Suspense>
        </ErrorBoundary>
      </main>

      <UserMenu isOpen={userMenuOpen} onClose={() => setUserMenuOpen(false)} />
      <IdleTimeoutWatcher />
      <ChangePasswordModal
        isOpen={mustChangePassword}
        forced
        onClose={() => {}}
        onSuccess={() => qc.invalidateQueries({ queryKey: ['auth', 'status'] })}
      />
    </div>
  );
}

function AppBackground() {
  return (
    <>
      <div className="animated-bg" aria-hidden="true">
        <div className="space-depth space-depth-app">
          <div className="space-nebula nebula-a" />
          <div className="space-nebula nebula-b" />
          <div className="space-nebula nebula-c" />
          <div className="space-vignette" />
        </div>
      </div>
      <StarfieldCanvas className="app-particles" />
    </>
  );
}
