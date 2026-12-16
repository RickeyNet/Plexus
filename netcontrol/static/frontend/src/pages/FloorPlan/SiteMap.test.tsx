// The Site map of the Floor Plans page: sites placed by latitude and
// longitude, and the ones without a place listed instead.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { GeoFlaggedHost, GeoSiteSummary } from '@/api/floorPlan';

import { FlaggedList } from './SiteFlaggedModal';
import { SiteMap } from './SiteMap';
import { mapView, placeSites, siteCounts, siteState } from './siteGeography';

function site(id: number, name: string, extra: Partial<GeoSiteSummary> = {}): GeoSiteSummary {
  return {
    id,
    name,
    online_count: 0,
    offline_count: 0,
    unknown_count: 0,
    placed_device_count: 0,
    floor_count: 0,
    ...extra,
  };
}

// Two invented places: one north and east, one south and west.
const NORTH = site(1, 'North example', {
  lat: 51.5,
  lng: 10.25,
  health_state: 'ok',
  health_counts: { ok: 4 },
});
const SOUTH = site(2, 'South example', {
  lat: -30,
  lng: -60.5,
  health_state: 'down',
  health_counts: { down: 1, ok: 2 },
});
const NOWHERE = site(3, 'Nowhere example', { lat: 12, lng: null, health_state: null });

const render = (sites: GeoSiteSummary[]) =>
  renderToStaticMarkup(
    <MemoryRouter>
      <SiteMap sites={sites} />
    </MemoryRouter>,
  );

describe('placeSites', () => {
  it('puts two coordinates where they belong, the worst site first', () => {
    const { located, unlocated } = placeSites([NORTH, SOUTH, NOWHERE]);
    expect(located.map((l) => [l.site.name, l.x, l.y])).toEqual([
      ['South example', -60.5, 30],
      ['North example', 10.25, -51.5],
    ]);
    expect(unlocated.map((s) => s.name)).toEqual(['Nowhere example']);
  });

  it('keeps a site on the equator and prime meridian, and drops one out of range', () => {
    const { located, unlocated } = placeSites([
      site(4, 'Zero', { lat: 0, lng: 0 }),
      site(5, 'Out', { lat: 95, lng: 0 }),
      site(6, 'Unset'),
    ]);
    expect(located.map((l) => l.site.name)).toEqual(['Zero']);
    expect(unlocated.map((s) => s.name)).toEqual(['Out', 'Unset']);
  });
});

describe('mapView', () => {
  const holds = (view: ReturnType<typeof mapView>, x: number, y: number) =>
    x >= view.x && x <= view.x + view.width && y >= view.y && y <= view.y + view.height;

  it('holds every point inside the world', () => {
    const view = mapView(placeSites([NORTH, SOUTH]).located);
    expect(holds(view, 10.25, -51.5)).toBe(true);
    expect(holds(view, -60.5, 30)).toBe(true);
    expect(view.height).toBe(view.width / 2);
  });

  it('keeps one point in its surroundings, and shows the world with none', () => {
    expect(mapView([{ x: 179, y: -89 }])).toEqual({ x: 120, y: -90, width: 60, height: 30 });
    expect(mapView([])).toEqual({ x: -180, y: -90, width: 360, height: 180 });
  });
});

describe('site state', () => {
  it('names the worst state and counts the devices', () => {
    expect(siteState(SOUTH)).toEqual({ label: 'Down', tone: 'danger' });
    expect(siteCounts(SOUTH)).toBe('1 down, 2 OK');
    expect(siteState(NOWHERE)).toEqual({ label: 'No devices', tone: 'neutral' });
    expect(siteCounts(NOWHERE)).toBe('');
  });
});

describe('SiteMap', () => {
  it('draws the located sites in their state and lists the unlocated one', () => {
    const html = render([NORTH, SOUTH, NOWHERE]);
    expect(html.match(/<circle/g)).toHaveLength(2);
    expect(html).toContain('<title>South example: Down (1 down, 2 OK)</title>');
    expect(html).toContain('cx="-60.5" cy="30"');
    expect(html).toContain('cx="10.25" cy="-51.5"');
    expect(html).not.toContain('data-site="3"');
    expect(html).toContain('aria-label="Not on the map"');
    expect(html).toContain('Nowhere example');
  });

  it('opens each site from its marker and its listed name', () => {
    const html = render([NORTH, NOWHERE]);
    expect(html).toContain('aria-label="Flagged devices of North example: OK" style="cursor:pointer" role="button"');
    expect(html).toContain('aria-label="Flagged devices of Nowhere example">Nowhere example</button>');
  });

  it('says so when no site has a location, or there is no site', () => {
    const html = render([NOWHERE]);
    expect(html).not.toContain('<svg');
    expect(html).toContain('No site has a location yet');
    expect(render([])).toContain('No sites yet');
  });
});

describe('FlaggedList', () => {
  const HOST: GeoFlaggedHost = {
    host_id: 7,
    hostname: 'edge-example',
    ip_address: '192.0.2.7',
    state: 'critical',
  };
  const list = (counts: Record<string, number>, hosts: GeoFlaggedHost[]) =>
    renderToStaticMarkup(
      <MemoryRouter>
        <FlaggedList counts={counts} hosts={hosts} />
      </MemoryRouter>,
    );

  it('links to the device and its top reason with Monitoring access', () => {
    const html = list({ critical: 1, ok: 2 }, [{
      ...HOST,
      monitoring: {
        reason_count: 1,
        top_reason: {
          kind: 'alert', severity: 'critical', since: null, message: 'CPU above limit', subject: null,
          alert_id: 23, alert_type: 'threshold', metric: 'cpu', value: 95, threshold: 90,
          rule_id: null, rule_name: '', acknowledged: false,
        },
      },
    }]);
    expect(html).toContain('href="/devices/7"');
    expect(html).toContain('href="/monitoring/alerts/23"');
    expect(html).toContain('CPU above limit');
    expect(html).toContain('1 flagged device. Devices at this site: 1 critical, 2 OK.');
  });

  it('shows the same count, name and state without Monitoring access, but no links', () => {
    const html = list({ critical: 1, ok: 2 }, [HOST]);
    expect(html).toContain('edge-example');
    expect(html).toContain('Critical');
    expect(html).toContain('1 flagged device. Devices at this site: 1 critical, 2 OK.');
    expect(html).not.toContain('href=');
  });

  it('says so when nothing is flagged', () => {
    expect(list({ ok: 3 }, [])).toContain('Devices at this site: 3 OK.');
    expect(list({}, [])).toContain('This site has no devices you can see.');
  });
});
