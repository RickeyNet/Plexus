import { useMemo, useState, type ReactNode } from 'react';
import { NavLink, useLocation } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { pluginNavEntries, usePluginManifest } from '@/api/plugins';
import { safeGet, safeSet } from '@/lib/appearance';
import { CHANGE_LOG_FEATURES } from '@/lib/objectChanges';
import { prefetchRoute } from '@/lib/pageLoaders';
import {
  parseCollapsedPref,
  resolveCollapsed,
  serializeCollapsedPref,
  SIDEBAR_COLLAPSED_KEY,
  SIDEBAR_MOBILE_QUERY,
  SIDEBAR_NARROW_QUERY,
} from '@/lib/sidebarState';
import { useMediaQuery } from '@/lib/useMediaQuery';

import { useAddSource } from './AddSourceProvider-context';
import { isNavItemVisible, type NavGate } from './navVisibility';

// Navigation mirrors the legacy SPA sidebar (netcontrol/static/index.html). Each
// item is either an internal React route (`to`) or a link back to the legacy UI
// (`href`) when the page hasn't been ported yet. The legacy app lives at /, so
// hrefs use `/#<page>` to land on the correct legacy page hash route.

type Icon = ReactNode;

// Gating fields (feature / altFeature / visKey) and the visibility rules are
// in navVisibility.ts.
interface RouteItem extends NavGate {
  label: string;
  icon: Icon;
  to: string;
}

interface LegacyItem extends NavGate {
  label: string;
  icon: Icon;
  href: string;
}

interface NavGroup {
  id: string;
  label: string;
  icon: Icon;
  children: (RouteItem | LegacyItem)[];
}

type TopItem = RouteItem | LegacyItem | NavGroup;

const isGroup = (i: TopItem): i is NavGroup => 'children' in i;
const isRoute = (i: RouteItem | LegacyItem): i is RouteItem => 'to' in i;

const ic = {
  dashboard: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="3" y="3" width="7" height="7" />
      <rect x="14" y="3" width="7" height="7" />
      <rect x="14" y="14" width="7" height="7" />
      <rect x="3" y="14" width="7" height="7" />
    </svg>
  ),
  inventory: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="2" y="3" width="20" height="14" rx="2" ry="2" />
      <line x1="8" y1="21" x2="16" y2="21" />
      <line x1="12" y1="17" x2="12" y2="21" />
    </svg>
  ),
  software: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 2l7 4v6c0 5-3.5 8.5-7 10-3.5-1.5-7-5-7-10V6l7-4z" />
      <path d="M9 12l2 2 4-4" />
    </svg>
  ),
  playbooks: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
      <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
    </svg>
  ),
  jobs: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2" />
    </svg>
  ),
  templates: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
      <polyline points="14 2 14 8 20 8" />
      <line x1="16" y1="13" x2="8" y2="13" />
      <line x1="16" y1="17" x2="8" y2="17" />
      <polyline points="10 9 9 9 8 9" />
    </svg>
  ),
  credentials: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
      <path d="M7 11V7a5 5 0 0 1 10 0v4" />
    </svg>
  ),
  network: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="5" r="3" />
      <circle cx="5" cy="19" r="3" />
      <circle cx="19" cy="19" r="3" />
      <line x1="12" y1="8" x2="5" y2="16" />
      <line x1="12" y1="8" x2="19" y2="16" />
    </svg>
  ),
  topology: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="6" cy="6" r="3" />
      <circle cx="18" cy="6" r="3" />
      <circle cx="18" cy="18" r="3" />
      <circle cx="6" cy="18" r="3" />
      <line x1="9" y1="6" x2="15" y2="6" />
      <line x1="18" y1="9" x2="18" y2="15" />
      <line x1="9" y1="18" x2="15" y2="18" />
      <line x1="6" y1="9" x2="6" y2="15" />
    </svg>
  ),
  ipam: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3 7h18" />
      <path d="M6 3v8" />
      <path d="M18 3v8" />
      <rect x="3" y="11" width="18" height="10" rx="2" />
      <path d="M7 15h4" />
      <path d="M13 15h4" />
      <path d="M7 18h10" />
    </svg>
  ),
  virtualization: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="2" y="3" width="20" height="14" rx="2" />
      <rect x="6" y="7" width="5" height="6" rx="1" />
      <rect x="13" y="7" width="5" height="6" rx="1" />
      <path d="M8 21h8" />
      <path d="M12 17v4" />
    </svg>
  ),
  cloud: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M17.5 19H9a4 4 0 1 1 .8-7.92A5 5 0 0 1 19 13a3 3 0 0 1-1.5 6z" />
      <path d="M3 19h6" />
    </svg>
  ),
  monitoring: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
    </svg>
  ),
  config: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
      <polyline points="14 2 14 8 20 8" />
      <path d="M12 18v-6" />
      <path d="M9 15l3 3 3-3" />
    </svg>
  ),
  compliance: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
      <polyline points="9 12 11 14 15 10" />
    </svg>
  ),
  changes: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 2L2 7l10 5 10-5-10-5z" />
      <path d="M2 17l10 5 10-5" />
      <path d="M2 12l10 5 10-5" />
    </svg>
  ),
  reports: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
      <polyline points="7 10 12 15 17 10" />
      <line x1="12" y1="15" x2="12" y2="3" />
    </svg>
  ),
  graphs: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M18 20V10" />
      <path d="M12 20V4" />
      <path d="M6 20v-6" />
    </svg>
  ),
  upgrades: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
      <polyline points="17 8 12 3 7 8" />
      <line x1="12" y1="3" x2="12" y2="15" />
    </svg>
  ),
  federation: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="3" />
      <circle cx="4" cy="6" r="2" />
      <circle cx="20" cy="6" r="2" />
      <circle cx="4" cy="18" r="2" />
      <circle cx="20" cy="18" r="2" />
      <line x1="6" y1="7" x2="10" y2="10" />
      <line x1="14" y1="10" x2="18" y2="7" />
      <line x1="6" y1="17" x2="10" y2="14" />
      <line x1="14" y1="14" x2="18" y2="17" />
    </svg>
  ),
  floorPlan: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z" />
      <circle cx="12" cy="10" r="3" />
    </svg>
  ),
  lab: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M9 2v6L4 18a2 2 0 0 0 2 3h12a2 2 0 0 0 2-3l-5-10V2" />
      <line x1="9" y1="2" x2="15" y2="2" />
    </svg>
  ),
  plugin: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="4" y="4" width="16" height="16" rx="2" />
      <path d="M9 4v4" />
      <path d="M15 4v4" />
      <path d="M8 12h8" />
    </svg>
  ),
  help: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="10" />
      <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
      <line x1="12" y1="17" x2="12.01" y2="17" />
    </svg>
  ),
  settings: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" />
    </svg>
  ),
  user: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" />
      <circle cx="12" cy="7" r="4" />
    </svg>
  ),
  addSource: (
    <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="9" />
      <line x1="12" y1="8" x2="12" y2="16" />
      <line x1="8" y1="12" x2="16" y2="12" />
    </svg>
  ),
  chevron: (
    <svg className="nav-group-chevron nav-label" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="6 9 12 15 18 9" />
    </svg>
  ),
};

const NAV: TopItem[] = [
  { label: 'Dashboard', icon: ic.dashboard, to: '/', feature: 'dashboard' },
  {
    id: 'assets',
    label: 'Assets',
    icon: ic.templates,
    children: [
      { label: 'Inventory', icon: ic.inventory, to: '/inventory', feature: 'inventory' },
      // Hardware components and their serials, and the changes to them.
      { label: 'Hardware', icon: ic.inventory, to: '/hardware', feature: 'inventory' },
      { label: 'IPAM', icon: ic.ipam, to: '/ipam', feature: 'ipam' },
      { label: 'Virtualization', icon: ic.virtualization, to: '/virtualization', feature: 'virtualization' },
      // Regions, sites, tenant groups and tenants.
      { label: 'Organization', icon: ic.floorPlan, to: '/organization', feature: 'organization' },
      { label: 'Routing', icon: ic.network, to: '/routing', feature: 'routing' },
      { label: 'Circuits', icon: ic.network, to: '/circuits', feature: 'circuits' },
      { label: 'DCIM', icon: ic.inventory, to: '/dcim', feature: 'dcim' },
      // Sync jobs with NetBox, Nautobot and ServiceNow.
      { label: 'Sync', icon: ic.federation, to: '/sync', feature: 'sync' },
      // Software - Versions tab (`software`), Upgrades tab (`upgrades`) and
      // Lifecycle tab (`lifecycle`).
      { label: 'Software', icon: ic.software, to: '/software', feature: ['software', 'upgrades', 'lifecycle'] },
      { label: 'Federation', icon: ic.federation, to: '/federation', feature: 'federation' },
    ],
  },
  {
    id: 'observe',
    label: 'Observe',
    icon: ic.graphs,
    children: [
      // Monitoring - its tabs gate on `monitoring`; the Configure tab also
      // holds the graph templates (`graph-templates`, the former Graphs page).
      { label: 'Monitoring', icon: ic.monitoring, to: '/monitoring', feature: ['monitoring', 'graph-templates'] },
      { label: 'Compare Metrics', icon: ic.graphs, to: '/metric-compare', feature: 'monitoring' },
      { label: 'Top Lists', icon: ic.graphs, to: '/top-lists', feature: 'dashboard' },
      { label: 'Topology', icon: ic.topology, to: '/topology', feature: 'topology' },
      { label: 'Floor Plans', icon: ic.floorPlan, to: '/floor-plan', feature: 'floor-plan' },
      // Network Tools - MAC Tracking, Traffic Analysis, the topology
      // Reachability and Summarize tabs and the AP Planner (floor plans),
      // each gated on its own feature by the page.
      { label: 'Network Tools', icon: ic.network, to: '/network-tools', feature: ['mac-tracking', 'traffic-analysis', 'topology', 'floor-plan'] },
      { label: 'Cloud Visibility', icon: ic.cloud, to: '/cloud-visibility', feature: 'cloud-visibility' },
      { label: 'Reports', icon: ic.reports, to: '/reports', feature: 'reports' },
    ],
  },
  {
    id: 'change',
    label: 'Change',
    icon: ic.jobs,
    children: [
      // Delegator - single entry covering Assignments / Tasks / Instructions.
      // Visible if the user has any of the three underlying sub-features.
      // Lands on the Assignments tab by default. Credentials live in
      // Settings > Authentication.
      { label: 'Delegator', icon: ic.playbooks, to: '/assignments', feature: ['playbooks', 'jobs', 'templates'] },
      // Configuration - Drift and Intended tabs (`config-drift`) and the Backups
      // tab with config search (`config-backups`); the page gates each tab itself.
      { label: 'Configuration', icon: ic.config, to: '/configuration', feature: ['config-drift', 'config-backups'], visKey: 'configuration' },
      // Compliance - profile tabs (`compliance`) and the CIS Audit tab, whose
      // audit API is gated on `reports`; the page gates each tab itself.
      { label: 'Compliance', icon: ic.compliance, to: '/compliance', feature: ['compliance', 'reports'] },
      { label: 'Changes', icon: ic.changes, to: '/change-management', feature: ['risk-analysis', 'deployments', ...CHANGE_LOG_FEATURES], visKey: 'change-management' },
      { label: 'Lab / Digital Twin', icon: ic.lab, to: '/lab', feature: 'lab' },
    ],
  },
  { label: 'Help', icon: ic.help, to: '/help' },
  { label: 'Settings', icon: ic.settings, to: '/settings' },
];

// `collapsed`: the rail shows icons only, so each link names itself in a tooltip.
function NavItem({ item, child, collapsed }: { item: RouteItem | LegacyItem; child?: boolean; collapsed: boolean }) {
  const cls = child ? 'nav-link nav-child-link' : 'nav-link';
  if (isRoute(item)) {
    // Warm the page's chunk on hover/focus so it's usually downloaded before
    // the click - turning a click-then-wait into an instant navigation.
    const warm = () => prefetchRoute(item.to);
    return (
      <NavLink
        to={item.to}
        end={item.to === '/'}
        className={({ isActive }) => (isActive ? `${cls} active` : cls)}
        onMouseEnter={warm}
        onFocus={warm}
        title={collapsed ? item.label : undefined}
      >
        {item.icon}
        <span className="nav-label">{item.label}</span>
      </NavLink>
    );
  }
  return (
    <a href={item.href} className={cls} title={collapsed ? item.label : 'Open in classic UI'}>
      {item.icon}
      <span className="nav-label">{item.label}</span>
    </a>
  );
}

// In the collapsed rail the group header is hidden and the children show as
// icons (style.css), so every page stays one click away.
function NavGroupItem({ group, currentPath, collapsed }: { group: NavGroup; currentPath: string; collapsed: boolean }) {
  const hasActiveChild = group.children.some(
    (c) => isRoute(c) && (c.to === currentPath || (c.to !== '/' && currentPath.startsWith(c.to))),
  );
  // Groups start collapsed to keep the nav short. The group holding the
  // current page is open so its active link is never hidden; a click
  // overrides that until navigation moves into or out of the group.
  const [override, setOverride] = useState<boolean | null>(null);
  const [prevActive, setPrevActive] = useState(hasActiveChild);
  if (prevActive !== hasActiveChild) {
    setPrevActive(hasActiveChild);
    setOverride(null);
  }
  const expanded = override ?? hasActiveChild;
  return (
    <div className={`nav-group${expanded ? ' expanded' : ''}`}>
      <a
        href="#"
        className={`nav-link nav-group-toggle${hasActiveChild ? ' has-active-child' : ''}`}
        aria-expanded={expanded}
        onClick={(e) => {
          e.preventDefault();
          setOverride(!expanded);
        }}
      >
        {group.icon}
        <span className="nav-label">{group.label}</span>
        {ic.chevron}
      </a>
      <div className="nav-group-children">
        <div className="nav-group-children-inner">
          {group.children.map((c) => (
            <NavItem key={c.label} item={c} child collapsed={collapsed} />
          ))}
        </div>
      </div>
    </div>
  );
}

interface SidebarProps {
  username: string;
  mobileOpen: boolean;
  onMobileClose: () => void;
  onOpenUserMenu: () => void;
}

export function Sidebar({ username, mobileOpen, onMobileClose, onOpenUserMenu }: SidebarProps) {
  const mobile = useMediaQuery(SIDEBAR_MOBILE_QUERY);
  const narrow = useMediaQuery(SIDEBAR_NARROW_QUERY);
  const [pref, setPref] = useState(() => parseCollapsedPref(safeGet(SIDEBAR_COLLAPSED_KEY)));
  // A toggle made in the narrow band lasts until the viewport leaves it.
  const [narrowOverride, setNarrowOverride] = useState<boolean | null>(null);
  const [prevNarrow, setPrevNarrow] = useState(narrow);
  if (prevNarrow !== narrow) {
    setPrevNarrow(narrow);
    setNarrowOverride(null);
  }
  const collapsed = resolveCollapsed({ mobile, narrow, pref, narrowOverride });
  const toggleCollapsed = () => {
    if (narrow) {
      setNarrowOverride(!collapsed);
      return;
    }
    setPref(!collapsed);
    safeSet(SIDEBAR_COLLAPSED_KEY, serializeCollapsedPref(!collapsed));
  };
  const { pathname } = useLocation();
  const { data: auth } = useAuthStatus();
  const addSource = useAddSource();
  // Plugin pages (docs/plugin-development.md): one Plugins group, listing the
  // entries of every active plugin the user may use.
  const { data: pluginManifest } = usePluginManifest(Boolean(auth?.authenticated));

  const visibleNav = useMemo(() => {
    const ctx = {
      isAdmin: auth?.role === 'admin',
      access: new Set(auth?.feature_access ?? []),
      hidden: new Set(auth?.feature_visibility_hidden ?? []),
    };
    // An entry gating on an array of features (Delegator, Software) is hidden
    // globally only when every one of its features is - see navVisibility.ts.
    const isItemVisible = (i: RouteItem | LegacyItem): boolean => isNavItemVisible(i, ctx);

    const pluginChildren: RouteItem[] = pluginNavEntries(pluginManifest).map((e) => ({
      label: e.label,
      icon: ic.plugin,
      to: e.to,
      feature: e.feature,
      // Not in the Features catalogue: never hidden globally.
      visKey: '',
    }));
    const nav: TopItem[] = pluginChildren.length
      ? [...NAV.slice(0, -1), { id: 'plugins', label: 'Plugins', icon: ic.plugin, children: pluginChildren }, NAV[NAV.length - 1]]
      : NAV;

    return nav.flatMap((item): TopItem[] => {
      if (!isGroup(item)) {
        return isItemVisible(item) ? [item] : [];
      }
      const children = item.children.filter(isItemVisible);
      return children.length ? [{ ...item, children }] : [];
    });
  }, [auth?.role, auth?.feature_access, auth?.feature_visibility_hidden, pluginManifest]);

  const navClass = [
    'sidebar',
    collapsed ? 'collapsed' : '',
    mobileOpen ? 'mobile-open' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <nav
      className={navClass}
      aria-label="Main navigation"
      onClick={(e) => {
        // Close the mobile drawer once a destination is picked; a group
        // header only opens or closes its list, so the drawer stays.
        if (mobileOpen && (e.target as Element).closest('.nav-link:not(.nav-group-toggle)')) onMobileClose();
      }}
    >

      <div className="sidebar-top">
        <div className="nav-brand">
          <div className="nav-orb" aria-hidden="true" />
          <span className="nav-brand-text">Plexus</span>
        </div>
        <button
          className="sidebar-toggle"
          onClick={toggleCollapsed}
          title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          aria-expanded={!collapsed}
        >
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <polyline points="15 18 9 12 15 6" />
          </svg>
        </button>
      </div>
      <div className="nav-links">
        {/* An action, not a page: opens the Add source dialog over the current page. */}
        {addSource.available && (
          <button
            type="button"
            className="nav-link nav-action"
            title={collapsed ? 'Add source' : 'Connect Meraki, Cato, a firewall manager or a cloud account'}
            onClick={addSource.open}
          >
            {ic.addSource}
            <span className="nav-label">Add source</span>
          </button>
        )}
        {visibleNav.map((item) =>
          isGroup(item) ? (
            <NavGroupItem key={item.id} group={item} currentPath={pathname} collapsed={collapsed} />
          ) : (
            <NavItem key={item.label} item={item} collapsed={collapsed} />
          ),
        )}
      </div>
      <div className="sidebar-bottom">
        <a
          href="#"
          className="nav-link nav-user"
          title={collapsed ? username : undefined}
          onClick={(e) => {
            e.preventDefault();
            onOpenUserMenu();
          }}
        >
          {ic.user}
          <span className="nav-label nav-user-label">{username}</span>
        </a>
      </div>
    </nav>
  );
}
