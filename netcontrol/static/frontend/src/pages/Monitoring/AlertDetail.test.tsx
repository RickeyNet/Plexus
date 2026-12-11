// The alert detail page (/monitoring/alerts/:alertId), rendered without a DOM
// at a URL; the API hooks are mocked with invented data.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes, matchRoutes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import type { AlertHostContext, MonitoringAlertDetail } from '@/api/monitoring';

import { AlertDetail } from './AlertDetail';
import { alertDetailLink, alertState, parseAlertId } from './helpers';

const state = vi.hoisted(() => ({
  asked: [] as (number | null)[],
  result: null as null | Record<string, unknown>,
}));

vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ alert: vi.fn(), confirm: vi.fn() }) }));
vi.mock('@/pages/Deployments/DeploymentCorrelationModal', () => ({ DeploymentCorrelationModal: () => null }));
vi.mock('@/api/deployments', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/deployments')>()),
  useAlertCorrelation: () => ({
    data: {
      alert: {},
      related_deployments: [{ id: 3, name: 'Push NTP servers', status: 'completed', started_at: '2026-01-02 03:00:00' }],
      related_drift_events: [],
    },
    isError: false,
    isPending: false,
  }),
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useMonitoringAlert: (id: number | null) => {
    state.asked.push(id);
    return state.result;
  },
  useAcknowledgeAlert: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

// Invented host: in the inventory, linked to a Cato site it was imported from.
const HOST: AlertHostContext = {
  host_id: 7,
  hostname: 'edge-rtr-02.example.com',
  ip_address: '198.51.100.2',
  device_type: 'cisco_ios',
  group_id: 3,
  group_name: 'Branch routers',
  monitoring_mode: null,
  effective_monitoring_mode: 'full',
  monitoring_mode_source: 'group',
  monitored_by: 'poll',
  poller: null,
  source_linked: true,
  source: {
    provider: 'cato',
    org_ref: 9,
    org_name: 'Example account',
    device_id: 'site:41',
    name: 'Branch 41',
    state: 'up',
    raw_status: 'connected',
    state_since: '2026-01-01 08:00:00',
    last_collected_at: '2026-01-02 03:00:00',
    missing: false,
  },
};

const DETAIL: MonitoringAlertDetail = {
  alert: {
    id: 42,
    host_id: 7,
    hostname: 'edge-rtr-02.example.com',
    alert_type: 'threshold',
    metric: 'cpu',
    severity: 'critical',
    original_severity: 'warning',
    message: "Rule 'Branch CPU high': cpu = 92.0 >= 85.0",
    value: 92,
    threshold: 85,
    dedup_key: '7:cpu:rule:4',
    acknowledged: false,
    created_at: '2026-01-02 03:04:05',
    last_seen_at: '2026-01-02 03:09:05',
    occurrence_count: 2,
    escalated: true,
    escalated_at: '2026-01-02 03:34:05',
    escalation_count: 1,
    rule_id: 4,
    cleared_at: null,
    still_active: 0,
  },
  host: HOST,
  rule: { id: 4, name: 'Branch CPU high', metric: 'cpu', operator: '>=', value: 85, severity: 'warning' },
};

function ok(data: MonitoringAlertDetail) {
  return { data, isError: false, isPending: false, isFetching: false, error: null, refetch: vi.fn() };
}

function failed(error: Error) {
  return { data: undefined, isError: true, isPending: false, isFetching: false, error, refetch: vi.fn() };
}

function render(url = alertDetailLink(42)) {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/monitoring/alerts/:alertId" element={<AlertDetail />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  state.asked = [];
  state.result = ok(DETAIL);
});

describe('AlertDetail', () => {
  it('shows the alert facts, what raised it and the actions', () => {
    const html = render();
    expect(state.asked.at(-1)).toBe(42);
    expect(html).toContain('edge-rtr-02.example.com · cpu');
    expect(html).toContain('Open');
    expect(html).toContain('Escalated');
    expect(html).toContain("Rule &#x27;Branch CPU high&#x27;: cpu = 92.0 &gt;= 85.0");
    // What raised it, from the rule.
    expect(html).toContain('The alert rule &quot;Branch CPU high&quot;: a poll of this device found cpu &gt;= 85.');
    for (const label of ['Alert type', 'Value', 'Threshold', 'Original severity', 'Occurrences', 'Escalated at', 'Dedup key']) {
      expect(html).toContain(`>${label}</dt>`);
    }
    expect(html).toContain('<code>7:cpu:rule:4</code>');
    expect(html).toContain('href="/monitoring/configure"');
    expect(html).toContain('>Branch CPU high (#4)</a>');
    expect(html).toContain('>Acknowledge</button>');
    expect(html).toContain('href="/monitoring/alerts?host=7"');
    expect(html).toContain('href="/devices/7"');
    // The related deployments of the correlation, in the shared lists.
    expect(html).toContain('Push NTP servers');
    expect(html).toContain('Possibly Related Deployments');
  });

  it('says what the host is and the topology source it came from', () => {
    const html = render();
    expect(html).toContain('198.51.100.2');
    expect(html).toContain('Branch routers');
    expect(html).toContain('Full (ping, SNMP, SSH) (from the group)');
    expect(html).toContain('>Poll</dd>');
    expect(html).toContain('>Cato</dd>');
    expect(html).toContain('Example account');
    expect(html).toContain('Branch 41');
    expect(html).toContain('Up (source)');
    expect(html).toContain('>Last collection</dt>');
  });

  it('says when a host has no source link or is gone, and names an unreadable rule by number', () => {
    state.result = ok({ ...DETAIL, host: { ...HOST, source_linked: false, source: null }, rule: null });
    let html = render();
    expect(html).toContain('Not linked to a topology source device');
    expect(html).toContain('#4 (not available to you)');
    state.result = ok({ ...DETAIL, host: null });
    html = render();
    expect(html).toContain('no longer in the inventory');
  });

  it('shows an acknowledged alert still active, and a cleared one, without Acknowledge', () => {
    state.result = ok({
      ...DETAIL,
      alert: { ...DETAIL.alert, acknowledged: true, acknowledged_by: 'operator', still_active: 1 },
    });
    let html = render();
    expect(html).toContain('Acknowledged');
    expect(html).toContain('Still active');
    expect(html).toContain('>operator</dd>');
    expect(html).not.toContain('>Acknowledge</button>');
    state.result = ok({
      ...DETAIL,
      alert: { ...DETAIL.alert, acknowledged: true, cleared_at: '2026-01-02 04:00:00' },
    });
    html = render();
    expect(html).toContain('Cleared');
    expect(html).not.toContain('Still active');
  });

  it('shows not found for an id that is not a number or that the server does not know', () => {
    let html = render('/monitoring/alerts/abc');
    expect(state.asked.at(-1)).toBeNull();
    expect(html).toContain('Alert not found');
    expect(html).toContain('href="/monitoring/alerts"');
    state.result = failed(new ApiError(404, { detail: 'Alert not found' }, 'Alert not found'));
    html = render();
    expect(html).toContain('Alert not found');
    expect(html).toContain('Back to Alerts');
  });

  it('shows any other failure as a failed load with Retry', () => {
    state.result = failed(new ApiError(500, {}, 'Internal error'));
    const html = render();
    expect(html).toContain('Failed to load the alert');
    expect(html).not.toContain('Alert not found');
  });
});

describe('alert detail helpers and route', () => {
  it('reads only a positive whole number as the alert id', () => {
    expect(parseAlertId('42')).toBe(42);
    expect(parseAlertId('0')).toBeNull();
    expect(parseAlertId('4x')).toBeNull();
    expect(parseAlertId(undefined)).toBeNull();
    expect(parseAlertId('99999999999999999999')).toBeNull();
  });

  it('tells open, acknowledged and cleared alerts apart', () => {
    expect(alertState({ acknowledged: false, cleared_at: null })).toMatchObject({ label: 'Open', stillActive: false });
    expect(alertState({ acknowledged: true, cleared_at: null, still_active: 1 })).toMatchObject({
      label: 'Acknowledged',
      stillActive: true,
    });
    expect(alertState({ acknowledged: true, cleared_at: '2026-01-02 04:00:00' }).label).toBe('Cleared');
  });

  it('outranks the Monitoring tabs route only below /monitoring/alerts', () => {
    // The two routes as App.tsx declares them.
    const routes = [{ path: '/monitoring/:tab?/:sub?' }, { path: '/monitoring/alerts/:alertId' }];
    expect(matchRoutes(routes, '/monitoring/alerts/42')?.at(-1)?.route.path).toBe('/monitoring/alerts/:alertId');
    expect(matchRoutes(routes, '/monitoring/alerts')?.at(-1)?.route.path).toBe('/monitoring/:tab?/:sub?');
    expect(matchRoutes(routes, '/monitoring/configure/suppressions')?.at(-1)?.route.path).toBe(
      '/monitoring/:tab?/:sub?',
    );
  });
});
