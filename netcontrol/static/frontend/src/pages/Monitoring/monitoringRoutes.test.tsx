// The Monitoring routes of App.tsx: the old paths of the views that became
// sub-tabs redirect (PathRedirect), keeping the query string and hash, and
// the alert detail page still outranks the tab route.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes, matchRoutes, type To } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { PathRedirect } from '@/components/PathRedirect';

import { ALERT_VIEW_PATHS, MOVED_MONITORING_PATHS } from './monitoringTabs';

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
  ...ALERT_VIEW_PATHS.map((path) => ({ path })),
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
  it('moves the four old tab paths under their new tabs', () => {
    expect(Object.fromEntries(MOVED_MONITORING_PATHS.map(({ from, to }) => [from, to]))).toEqual({
      '/monitoring/wireless': '/monitoring/devices/wireless',
      '/monitoring/certificates': '/monitoring/devices/certificates',
      '/monitoring/security': '/monitoring/events/security',
      '/monitoring/sla': '/monitoring/availability/sla',
    });
  });

  it('redirects each old path, keeping its query string and hash, to a path the Monitoring page shows', () => {
    for (const { from, to } of MOVED_MONITORING_PATHS) {
      expect(routeOf(from)).toBe(from);
      expect(open(from)).toBe(`replace ${to}`);
      // The markup escapes the & of the query string.
      expect(open(`${from}?days=90&q=edge-fw-01#trends`)).toBe(`replace ${to}?days=90&amp;q=edge-fw-01#trends`);
      expect(routeOf(to)).toBe(TABS_ROUTE);
      expect(open(to)).toBe('monitoring-page');
    }
  });

  it('opens the Vendor alerts sub-tab on the Monitoring page, not as an alert id', () => {
    expect(ALERT_VIEW_PATHS).toEqual(['/monitoring/alerts/vendor']);
    // The static path outranks /monitoring/alerts/:alertId; a number still opens the alert.
    expect(routeOf('/monitoring/alerts/vendor')).toBe('/monitoring/alerts/vendor');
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
    ]) {
      expect(routeOf(path)).toBe(TABS_ROUTE);
    }
  });
});
