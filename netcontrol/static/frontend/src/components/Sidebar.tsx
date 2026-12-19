import { useMemo, useState } from 'react';
import { NavLink, useLocation } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { pluginNavEntries, usePluginManifest } from '@/api/plugins';
import { safeGet, safeSet } from '@/lib/appearance';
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
import { buildVisibleNav, ic, isGroup, isRoute, type LegacyItem, type NavGroup, type RouteItem } from './navItems';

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

  const visibleNav = useMemo(
    () =>
      buildVisibleNav(
        {
          isAdmin: auth?.role === 'admin',
          access: new Set(auth?.feature_access ?? []),
          hidden: new Set(auth?.feature_visibility_hidden ?? []),
        },
        pluginNavEntries(pluginManifest),
      ),
    [auth?.role, auth?.feature_access, auth?.feature_visibility_hidden, pluginManifest],
  );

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
