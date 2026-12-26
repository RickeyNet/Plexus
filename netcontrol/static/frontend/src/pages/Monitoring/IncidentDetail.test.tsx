// Incidents: the helpers, the Incidents panel of Monitoring > Alerts and the
// incident page (/monitoring/incidents/:incidentId), rendered without a DOM;
// the API hooks are mocked with invented data.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import type { MonitoringAlert, MonitoringIncident, MonitoringIncidentsPage } from '@/api/monitoring';
import { prefetchRoute } from '@/lib/pageLoaders';

import { IncidentDetail } from './IncidentDetail';
import { IncidentsPanel } from './IncidentsPanel';
import { incidentCause, incidentCounts, incidentLink, incidentState } from './incidents';

const state = vi.hoisted(() => ({
  asked: [] as (number | null)[],
  detail: null as null | Record<string, unknown>,
  page: null as null | Record<string, unknown>,
  map: null as null | Record<string, unknown>,
  mapAsked: [] as [string, number, boolean][],
  auth: { role: 'admin' } as { role: string; feature_access?: string[] },
  pathTests: [] as Record<string, unknown>[],
  probes: [] as Record<string, unknown>[],
}));

vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: state.auth }),
}));
vi.mock('@/api/serviceMonitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/serviceMonitoring')>()),
  usePathTests: () => ({ data: { path_tests: state.pathTests }, isError: false }),
  useProbes: () => ({ data: { probes: state.probes }, isError: false }),
}));
vi.mock('./ProblemMapCanvas', () => ({ default: () => null }));

vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useMonitoringIncident: (id: number | null) => {
    state.asked.push(id);
    return state.detail;
  },
  useMonitoringIncidents: () => state.page,
  useProblemTopology: (kind: string, id: number, enabled: boolean) => {
    state.mapAsked.push([kind, id, enabled]);
    return state.map;
  },
}));

const INCIDENT: MonitoringIncident = {
  id: 7,
  group_key: 'site:3',
  cause: 'site',
  site_id: 3,
  site_name: 'Branch North',
  root_host_id: 11,
  root_hostname: 'core-sw-1.example.com',
  title: 'core-sw-1.example.com down at Branch North',
  severity: 'critical',
  alert_count: 3,
  state: 'open',
  opened_at: '2026-01-02 03:00:00',
  last_alert_at: '2026-01-02 03:04:00',
  resolved_at: null,
  alerts: 3,
  unresolved_alerts: 2,
  hosts: 2,
};

const ALERT = {
  id: 41,
  host_id: 12,
  hostname: 'acc-sw-4.example.com',
  ip_address: '192.0.2.44',
  metric: 'host_unreachable',
  message: 'Unreachable behind core-sw-1.example.com',
  severity: 'info',
  state: 'open',
  acknowledged: 0,
  created_at: '2026-01-02 03:01:00',
  incident_id: 7,
} as unknown as MonitoringAlert;

function problemNode(fields: Record<string, unknown>) {
  return { ip: '', device_category: '', in_inventory: true, distance: 0, affected: false, subject: false, state: 'up', ...fields };
}

function render(path: string, element: React.ReactNode, route: string): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path={route} element={element} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  state.asked = [];
  state.detail = null;
  state.page = null;
  state.map = { data: undefined, isError: false };
  state.mapAsked = [];
  state.auth = { role: 'admin' };
  state.pathTests = [];
  state.probes = [];
});

describe('incident helpers', () => {
  it('links, states and counts', () => {
    expect(incidentLink(7)).toBe('/monitoring/incidents/7');
    expect(incidentState({ state: 'open' })).toEqual({ label: 'Open', tone: 'warning' });
    expect(incidentState({ state: 'resolved' })).toEqual({ label: 'Resolved', tone: 'success' });
    expect(incidentCounts(INCIDENT)).toBe('3 alerts on 2 devices, 2 not resolved');
    expect(incidentCounts({ alerts: 1, hosts: 1, unresolved_alerts: 1 })).toBe('1 alert on 1 device');
  });

  it('says what grouped the alerts', () => {
    expect(incidentCause(INCIDENT)).toBe('core-sw-1.example.com is down; alerts behind it and at Branch North');
    expect(incidentCause({ cause: 'site', root_hostname: '', site_name: 'Branch North' })).toBe(
      'Alerts at Branch North raised close together',
    );
    expect(incidentCause({ cause: 'root_cause', root_hostname: 'core-1', site_name: '' })).toBe(
      'core-1 is down; alerts behind it',
    );
  });

  it('warms the incident page chunk for its path', () => {
    expect(() => prefetchRoute('/monitoring/incidents/7')).not.toThrow();
  });
});

describe('IncidentsPanel', () => {
  it('lists the open incidents with the open count', () => {
    const page: MonitoringIncidentsPage = { incidents: [INCIDENT], total: 1, open: 1, all: 4 };
    state.page = { data: page, isError: false };
    const html = render('/monitoring/alerts', <IncidentsPanel />, '/monitoring/alerts');
    expect(html).toContain('Incidents');
    expect(html).toContain('1 open');
    expect(html).toContain('href="/monitoring/incidents/7"');
    expect(html).toContain('core-sw-1.example.com down at Branch North');
    expect(html).toContain('3 alerts on 2 devices, 2 not resolved');
  });

  it('says there is none open when only resolved ones exist', () => {
    state.page = { data: { incidents: [], total: 0, open: 0, all: 2 }, isError: false };
    expect(render('/monitoring/alerts', <IncidentsPanel />, '/monitoring/alerts')).toContain('No open incidents.');
  });

  it('renders nothing when there is no incident at all', () => {
    state.page = { data: { incidents: [], total: 0, open: 0, all: 0 }, isError: false };
    expect(render('/monitoring/alerts', <IncidentsPanel />, '/monitoring/alerts')).toBe('');
  });
});

describe('IncidentDetail', () => {
  const route = '/monitoring/incidents/:incidentId';

  it('shows the incident and its alerts', () => {
    state.detail = { data: { incident: INCIDENT, alerts: [ALERT] }, isError: false };
    const html = render('/monitoring/incidents/7', <IncidentDetail />, route);
    expect(state.asked).toContain(7);
    expect(html).toContain('core-sw-1.example.com down at Branch North');
    expect(html).toContain('Incident 7');
    expect(html).toContain('Branch North');
    expect(html).toContain('href="/monitoring/alerts/41"');
    expect(html).toContain('Unreachable behind core-sw-1.example.com');
  });

  it('draws the problem map around the root cause and says what is down', () => {
    state.detail = { data: { incident: INCIDENT, alerts: [ALERT] }, isError: false };
    state.map = {
      data: {
        nodes: [
          problemNode({ id: 11, host_id: 11, label: 'core-sw-1', subject: true, affected: true, state: 'down' }),
          problemNode({ id: 12, host_id: 12, label: 'acc-sw-4', affected: true, state: 'unreachable' }),
        ],
        links: [{ from: 11, to: 12 }],
        total: 2,
        truncated: false,
      },
      isError: false,
    };
    const html = render('/monitoring/incidents/7', <IncidentDetail />, route);
    expect(state.mapAsked).toContainEqual(['incidents', 7, true]);
    expect(html).toContain('Problem map');
    expect(html).toContain('Down: core-sw-1. Unreachable: acc-sw-4.');
    expect(html).toContain('href="/topology?host=11&amp;neighbors=1"');
    expect(html).not.toContain('No links');
  });

  const rooted = { ...INCIDENT, root_ip_address: '192.0.2.11' };

  it('traces from the root cause device to a destination typed on the page', () => {
    state.detail = { data: { incident: rooted, alerts: [ALERT] }, isError: false };
    const html = render('/monitoring/incidents/7', <IncidentDetail />, route);
    expect(html).toContain('Destination from core-sw-1.example.com');
    // Nothing is typed in a static render: the link carries the source, and
    // tracePath (lib/tracePath.test.ts) adds trace_dst from the box.
    expect(html).toContain('href="/topology?trace_src=192.0.2.11"');
  });

  it('traces both ends of the path test and probe its alerts are about, once each', () => {
    const check = (id: number, subject_kind: string, subject_ref: string) =>
      ({ ...ALERT, id, host_id: null, subject_kind, subject_ref }) as MonitoringAlert;
    state.pathTests = [{ id: 5, protocol: 'icmp', trace_source: '192.0.2.5', target: '198.51.100.5', hops: [] }];
    state.probes = [{ id: 6, probe_type: 'tcp', trace_source: '192.0.2.6', target: '198.51.100.6', port: 443 }];
    state.detail = {
      data: {
        incident: { ...INCIDENT, root_host_id: null, root_hostname: '' },
        alerts: [check(1, 'path_test', '5'), check(2, 'path_test', '5'), check(3, 'probe', '6')],
      },
      isError: false,
    };
    const html = render('/monitoring/incidents/7', <IncidentDetail />, route);
    expect(html.match(/Trace the path of this path test/g)).toHaveLength(1);
    expect(html).toContain('trace_src=192.0.2.5&amp;trace_dst=198.51.100.5');
    expect(html).toContain('trace_src=192.0.2.6&amp;trace_dst=198.51.100.6');
    expect(html).not.toContain('Trace from this device');
  });

  it('has no Path Mode without the topology feature', () => {
    state.auth = { role: 'user', feature_access: ['monitoring'] };
    state.detail = { data: { incident: rooted, alerts: [ALERT] }, isError: false };
    const html = render('/monitoring/incidents/7', <IncidentDetail />, route);
    expect(html).toContain('Incident 7');
    expect(html).not.toContain('Path Mode');
    expect(html).not.toContain('trace_src');
  });

  it('has no Path Mode with no root cause device and no device alerts', () => {
    state.detail = {
      data: { incident: { ...INCIDENT, root_host_id: null, root_hostname: '', root_ip_address: '' }, alerts: [] },
      isError: false,
    };
    const html = render('/monitoring/incidents/7', <IncidentDetail />, route);
    expect(html).toContain('Incident 7');
    expect(html).not.toContain('Path Mode');
  });

  it('shows not found for an unknown or unreadable incident', () => {
    state.detail = { data: undefined, isError: true, error: new ApiError(404, null, 'Incident not found') };
    expect(render('/monitoring/incidents/9', <IncidentDetail />, route)).toContain('Incident not found');
  });

  it('does not ask for an id that is not a number', () => {
    const html = render('/monitoring/incidents/abc', <IncidentDetail />, route);
    expect(html).toContain('Incident not found');
    expect(state.asked).toEqual([null]);
  });
});
