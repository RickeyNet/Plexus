import { useEffect, useId, useRef, useState } from 'react';
import { Link, NavLink, useLocation } from 'react-router';

import { prefetchRoute } from '@/lib/pageLoaders';

import { useAddSource } from './AddSourceProvider-context';
import { HeaderSearch } from './HeaderSearch';
import { ic, isRoute, type LegacyItem, type RouteItem } from './navItems';
import { activeSectionId, navSections, type NavSection } from './navSections';
import { useVisibleNav } from './useVisibleNav';

function SectionTab({ section, active, pathname }: { section: NavSection; active: boolean; pathname: string }) {
  const home = section.pages[0];
  const className = `topbar-section${active ? ' active' : ''}`;
  if (!isRoute(home)) {
    return <a href={home.href} className={className} title="Open in classic UI">{section.label}</a>;
  }
  const warm = () => prefetchRoute(home.to);
  return (
    <Link
      to={home.to}
      className={className}
      aria-current={active ? (pathname === home.to ? 'page' : 'true') : undefined}
      onMouseEnter={warm}
      onFocus={warm}
    >
      {section.label}
    </Link>
  );
}

function PageLink({ page }: { page: RouteItem | LegacyItem }) {
  if (!isRoute(page)) {
    return <a href={page.href} className="topbar-page" title="Open in classic UI">{page.label}</a>;
  }
  const warm = () => prefetchRoute(page.to);
  return (
    <NavLink
      to={page.to}
      end={page.to === '/'}
      className={({ isActive }) => (isActive ? 'topbar-page active' : 'topbar-page')}
      onMouseEnter={warm}
      onFocus={warm}
    >
      {page.label}
    </NavLink>
  );
}

interface TopBarProps {
  username: string;
  onOpenUserMenu: () => void;
}

/** The new interface's top bar (agent-index/frontend/new-ui.md), shown in place of the sidebar when the switch is on. */
export function TopBar({ username, onOpenUserMenu }: TopBarProps) {
  const { pathname } = useLocation();
  const addSource = useAddSource();
  const sections = navSections(useVisibleNav());
  const activeId = activeSectionId(sections, pathname);
  const pages = sections.find((x) => x.id === activeId)?.pages ?? [];
  const [menuOpen, setMenuOpen] = useState(false);
  const menuId = useId();
  const menuButton = useRef<HTMLButtonElement>(null);
  const sectionNav = useRef<HTMLElement>(null);

  // Phone width: the sections sit behind a menu button. Escape or a click outside closes it and
  // returns focus to the button; going to another page closes it too.
  const [shownAt, setShownAt] = useState(pathname);
  if (shownAt !== pathname) {
    setShownAt(pathname);
    setMenuOpen(false);
  }
  useEffect(() => {
    if (!menuOpen) return;
    sectionNav.current?.querySelector<HTMLElement>('a')?.focus();
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key !== 'Escape') return;
      setMenuOpen(false);
      menuButton.current?.focus();
    };
    const onDown = (ev: MouseEvent) => {
      const t = ev.target as Node;
      if (sectionNav.current?.contains(t) || menuButton.current?.contains(t)) return;
      setMenuOpen(false);
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onDown);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onDown);
    };
  }, [menuOpen]);

  return (
    <>
    <header className="topbar">
      <div className="nav-brand">
        <div className="nav-orb" aria-hidden="true" />
        <span className="nav-brand-text">PLEXUS</span>
      </div>
      <button
        ref={menuButton}
        type="button"
        className="btn btn-ghost topbar-menu"
        aria-label="Menu"
        aria-expanded={menuOpen}
        aria-controls={menuId}
        onClick={() => setMenuOpen((o) => !o)}
      >
        {ic.menu}
      </button>
      <nav
        id={menuId}
        ref={sectionNav}
        className={`topbar-sections${menuOpen ? ' open' : ''}`}
        aria-label="Main navigation"
        onClick={(ev) => {
          // The address does not change when the section's first page is already open, so close here too.
          if ((ev.target as HTMLElement).closest('a')) setMenuOpen(false);
        }}
      >
        {sections.map((s) => (
          <SectionTab key={s.id} section={s} active={s.id === activeId} pathname={pathname} />
        ))}
      </nav>
      <HeaderSearch />
      {addSource.available && (
        <button
          type="button"
          className="btn btn-secondary topbar-action"
          aria-label="Add source"
          title="Connect Meraki, Cato, a firewall manager or a cloud account"
          onClick={addSource.open}
        >
          {ic.addSource}
          <span className="topbar-action-label">Add source</span>
        </button>
      )}
      <button
        type="button"
        className="btn btn-ghost topbar-action"
        aria-haspopup="dialog"
        aria-label={`Account: ${username}`}
        title={username}
        onClick={onOpenUserMenu}
      >
        {ic.user}
        <span className="topbar-action-label">{username}</span>
      </button>
    </header>
    {pages.length > 1 && (
      <nav className="topbar-pages" aria-label="Section pages">
        {pages.map((page) => (
          <PageLink key={isRoute(page) ? page.to : page.href} page={page} />
        ))}
      </nav>
    )}
    </>
  );
}
