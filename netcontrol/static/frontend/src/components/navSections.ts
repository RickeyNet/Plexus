import { breadcrumbTrail } from '@/lib/breadcrumbs';

import { isGroup, isRoute, type LegacyItem, type RouteItem, type TopItem } from './navItems';

/** One section of the top bar: a tab that opens its first page. */
export interface NavSection {
  id: string;
  label: string;
  /** The section's visible pages, never empty. */
  pages: (RouteItem | LegacyItem)[];
}

/**
 * The shared page list as top bar sections: Dashboard, Assets, Observe, Change
 * and Settings. Plugin pages and Help belong to Settings, after its own page.
 */
export function navSections(nav: TopItem[]): NavSection[] {
  const sections: NavSection[] = [];
  const extras: NavSection['pages'] = [];
  let settings: NavSection | undefined;
  for (const item of nav) {
    if (isGroup(item)) {
      if (item.id === 'plugins') extras.push(...item.children);
      else sections.push({ id: item.id, label: item.label, pages: item.children });
    } else if (isRoute(item) && item.to === '/help') {
      extras.push(item);
    } else {
      const section = { id: item.label.toLowerCase(), label: item.label, pages: [item] };
      if (isRoute(item) && item.to === '/settings') settings = section;
      sections.push(section);
    }
  }
  settings?.pages.push(...extras);
  return sections;
}

const isUnder = (path: string, page: string) => path === page || (page !== '/' && path.startsWith(`${page}/`));

/** The id of the section holding `pathname`, or undefined when no visible section does. */
export function activeSectionId(sections: NavSection[], pathname: string): string | undefined {
  const find = (path: string) => sections.find((s) => s.pages.some((p) => isRoute(p) && isUnder(path, p.to)))?.id;
  // Pages outside the list belong to the page their breadcrumb starts from (a
  // device page to Inventory, /tasks to Delegator), custom dashboards to Dashboard.
  const home = isUnder(pathname, '/dashboards') ? '/' : breadcrumbTrail(pathname)[0]?.to;
  return find(pathname) ?? (home ? find(home) : undefined);
}
