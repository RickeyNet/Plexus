import { Link, useLocation } from 'react-router';

import { prefetchRoute } from '@/lib/pageLoaders';

import { useAddSource } from './AddSourceProvider-context';
import { HeaderSearch } from './HeaderSearch';
import { ic, isRoute } from './navItems';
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

  return (
    <header className="topbar">
      <div className="nav-brand">
        <div className="nav-orb" aria-hidden="true" />
        <span className="nav-brand-text">PLEXUS</span>
      </div>
      <nav className="topbar-sections" aria-label="Main navigation">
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
  );
}
