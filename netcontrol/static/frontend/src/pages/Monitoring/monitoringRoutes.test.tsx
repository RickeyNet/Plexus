// The Monitoring routes of App.tsx: the old paths of the views that became
// sub-tabs, and of Configure's sub-tabs folded into five, redirect
// (PathRedirect), keeping the query string and hash, and
// the alert detail page still outranks the tab route.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes, matchRoutes, type To } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { PathRedirect } from '@/components/PathRedirect';

import { MOVED_MONITORING_PATHS } from './monitoringTabs';

// <Navigate> moves in an effect, which a server render never runs; the mock
// prints where it would go instead.
vi.mock('react-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router')>();
  return {
    ...actual,
    Navigate: ({ to, replace }: { to: To; replace?: boolean }) =>
      `${replace ? 'replace' : 'push'} ${typeof to === 'string' ? to : actual.createPath(to)}`,
  };
});

const TABS_ROUTE = '/monitoring/:tab?/:sub?';
// The Monitoring routes as App.tsx declares them.
const ROUTES = [
  { path: TABS_ROUTE },
  { path: '/monitoring/alerts/:alertId' },
  ...MOVED_MONITORING_PATHS.map(({ from }) => ({ path: from })),
];
const routeOf = (pathname: string) => matchRoutes(ROUTES, pathname)?.at(-1)?.route.path;

/** What the router does with `url`: the redirect it makes, or the page it shows. */
function open(url: string): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        {MOVED_MONITORING_PATHS.map(({ from, to }) => (
          <Route key={from} path={from} element={<PathRedirect to={to} />} />
        ))}
        <Route path={TABS_ROUTE} element="monitoring-page" />
      </Routes>
    </MemoryRouter>,
  );
}

describe('Monitoring routes', () => {
  it('moves the old tab paths under their new tabs, and Vendor alerts into the one Alerts list', () => {
    expect(Object.fromEntries(MOVED_MONITORING_PATHS.map(({ from, to }) => [from, to]))).toEqual({
      '/monitoring/wireless': '/monitoring/devices/wireless',
      '/monitoring/certificates': '/monitoring/devices/certificates',
      '/monitoring/security': '/monitoring/events/security',
      '/monitoring/sla': '/monitoring/availability/sla',
      '/monitoring/alerts/vendor': '/monitoring/alerts',
      '/monitoring/configure/syslog-rules': '/monitoring/configure?kind=syslog',
      '/monitoring/configure/alert-feeds': '/monitoring/configure?kind=feed',
      '/monitoring/configure/graph-templates': '/monitoring/configure/graphs#graph-templates',
      '/monitoring/configure/host-templates': '/monitoring/configure/graphs#host-templates',
      '/monitoring/configure/graph-trees': '/monitoring/configure/graphs#graph-trees',
    });
  });

  it("folds Configure's old sub-tabs into Rules (by Kind) and Graphs (by section), merging the old link's query and hash", () => {
    expect(open('/monitoring/configure/syslog-rules')).toBe('replace /monitoring/configure?kind=syslog');
    expect(open('/monitoring/configure/syslog-rules?q=LINK#top')).toBe('replace /monitoring/configure?kind=syslog&amp;q=LINK#top');
    // The target's own Kind wins over one the old link carried.
    expect(open('/monitoring/configure/alert-feeds?kind=metric')).toBe('replace /monitoring/configure?kind=feed');
    // An old link's own hash is kept over the section's.
    expect(open('/monitoring/configure/graph-templates#mine')).toBe('replace /monitoring/configure/graphs#mine');
    for (const path of ['/monitoring/configure', '/monitoring/configure/graphs']) expect(open(path)).toBe('monitoring-page');
  });

  it.each(['graph-templates', 'host-templates', 'graph-trees'])('redirects the old %s sub-tab to its section', (section) => {
    const from = `/monitoring/configure/${section}`;
    expect(open(from)).toBe(`replace /monitoring/configure/graphs#${section}`);
    expect(open(`${from}?q=example`)).toBe(`replace /monitoring/configure/graphs?q=example#${section}`);
  });

  it('redirects each old path, keeping its query string and hash, to a path the Monitoring page shows', () => {
    // The Configure ones carry a query or hash of their own: the test above.
    for (const { from, to } of MOVED_MONITORING_PATHS.filter((m) => !/[?#]/.test(m.to))) {
      expect(routeOf(from)).toBe(from);
      expect(open(from)).toBe(`replace ${to}`);
      // The markup escapes the & of the query string.
      expect(open(`${from}?days=90&q=edge-fw-01#trends`)).toBe(`replace ${to}?days=90&amp;q=edge-fw-01#trends`);
      expect(routeOf(to)).toBe(TABS_ROUTE);
      expect(open(to)).toBe('monitoring-page');
    }
  });

  it('redirects the old Vendor alerts sub-tab, not open it as an alert id', () => {
    // The static path outranks /monitoring/alerts/:alertId; a number still opens the alert.
    expect(routeOf('/monitoring/alerts/vendor')).toBe('/monitoring/alerts/vendor');
    expect(open('/monitoring/alerts/vendor')).toBe('replace /monitoring/alerts');
    expect(routeOf('/monitoring/alerts/123')).toBe('/monitoring/alerts/:alertId');
    expect(routeOf('/monitoring/alerts')).toBe(TABS_ROUTE);
  });

  it('keeps the alert detail page and the other tab paths', () => {
    expect(routeOf('/monitoring/alerts/42')).toBe('/monitoring/alerts/:alertId');
    for (const path of [
      '/monitoring',
      '/monitoring/devices',
      '/monitoring/devices/wireless',
      '/monitoring/devices/certificates',
      '/monitoring/alerts',
      '/monitoring/events',
      '/monitoring/events/security',
      '/monitoring/availability',
      '/monitoring/availability/integrations',
      '/monitoring/availability/sla',
      '/monitoring/services/probes',
      '/monitoring/configure/suppressions',
      '/monitoring/configure/sla-targets',
      '/monitoring/configure/oid-profiles',
      '/monitoring/configure/device-definitions',
      '/monitoring/configure/graphs',
    ]) {
      expect(routeOf(path)).toBe(TABS_ROUTE);
    }
  });
});
