// The Right now summary above the alert list of Monitoring > Alerts, rendered
// without a DOM: the Dashboard's monitoring rows of Needs attention, from the
// same data and code, and nothing when nothing is wrong or the data is missing.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { DashboardResponse, DashboardTopology, DeviceHealth } from '@/api/dashboard';
import { buildIssues, issueSummary, monitoringIssues } from '@/pages/Dashboard/criticalIssues';

import { AlertsRightNow } from './AlertsRightNow';

const state = vi.hoisted(() => ({
  auth: { role: 'admin', feature_access: [] } as Record<string, unknown>,
  data: undefined as unknown,
  enabled: [] as boolean[],
}));

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/dashboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/dashboard')>()),
  useDashboard: (enabled = true) => {
    state.enabled.push(enabled);
    return { data: enabled ? state.data : undefined };
  },
}));

// Invented devices and integration rows.
const DEVICES: DeviceHealth[] = [
  { host_id: 1, hostname: 'core-sw-1', poll_status: 'ok' },
  { host_id: 2, hostname: 'edge-rtr-1', poll_status: 'error' },
  { host_id: 3, hostname: 'core-sw-3', poll_status: 'ok', if_down_count: 4 },
];
const TOPOLOGY = {
  entity_counts: { up: 5, degraded: 1, down: 12, unknown: 0, total: 18 },
  by_provider: {},
  problem_count: 13,
  problems: [],
} as unknown as DashboardTopology;

function dashboard(over: Partial<DashboardResponse> = {}): DashboardResponse {
  return {
    device_health: DEVICES,
    topology: TOPOLOGY,
    open_alerts: [{ severity: 'critical', hostname: 'edge-rtr-1', message: 'down' }],
    critical_open_alerts: 1,
    ...over,
  } as DashboardResponse;
}

function render(): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={['/monitoring/alerts']}>
      <AlertsRightNow />
    </MemoryRouter>,
  );
}

/** The label and detail of each row, as the page shows them. */
function rows(html: string): string[] {
  return [...html.matchAll(/<span class="dashboard-issue-label"><strong>(\d+)<\/strong> ([^<]+)<\/span>/g)].map(
    (m) => `${m[1]} ${m[2]}`,
  );
}

beforeEach(() => {
  state.auth = { role: 'admin', feature_access: [] };
  state.data = dashboard();
  state.enabled = [];
});

describe('AlertsRightNow', () => {
  it('shows the monitoring rows of the Dashboard, from the same code', () => {
    const html = render();
    const expected = monitoringIssues(DEVICES, TOPOLOGY);
    expect(rows(html)).toEqual(expected.map((i) => `${i.count} ${i.label}`));
    expect(rows(html)).toEqual(
      expect.arrayContaining([
        '1 device unreachable',
        '4 interfaces down on 1 device',
        '12 down on integrations',
        '1 degraded on integrations',
      ]),
    );
    // The Dashboard's rows for the same data, less the ones that are not monitoring.
    const dashboardRows = buildIssues({
      devices: DEVICES,
      alerts: [{ severity: 'critical', hostname: 'edge-rtr-1', message: 'down' }],
      backups: [],
      sources: [],
      topology: TOPOLOGY,
    });
    expect(dashboardRows.some((i) => i.key === 'alerts-critical')).toBe(true);
    expect(html).not.toContain('critical alert');
    for (const issue of expected) {
      if (issueSummary(issue)) expect(html).toContain(issueSummary(issue));
    }
    // Each named device opens its page, and the row says why (rules 1 and 2).
    expect(html).toContain('<a class="dashboard-issue-item" href="/devices/2" data-discover="true">edge-rtr-1</a>');
    expect(html).toContain('<a class="dashboard-issue-item" href="/devices/3/interfaces" data-discover="true">core-sw-3 (4)</a>');
    expect(html).toContain('<span class="dashboard-issue-why">Last poll failed</span>');
    expect(html).toContain('aria-label="Right now"');
    expect(html).toContain(`${expected.length} issues from the latest polls and collections`);
    expect(html).not.toMatch(/entit|\bhosts?\b/i);
  });

  it('counts interfaces down with the alert scope of the summary', () => {
    state.data = dashboard({
      device_health: [{ host_id: 3, hostname: 'core-sw-3', poll_status: 'ok', if_down_count: 40, if_down_alert_count: 1 }],
      topology: undefined,
      monitoring: { interface_down_alert_scope: 'critical' },
    });
    expect(rows(render())).toEqual(['1 critical interface down on 1 device']);
  });

  it('renders nothing when nothing is wrong', () => {
    state.data = dashboard({ device_health: [DEVICES[0]], topology: undefined });
    expect(render()).toBe('');
  });

  it('renders nothing while the summary loads or when it cannot load', () => {
    state.data = undefined;
    expect(render()).toBe('');
  });

  it('does not ask for the Dashboard summary without the dashboard feature', () => {
    state.auth = { role: 'user', feature_access: ['monitoring'] };
    expect(render()).toBe('');
    expect(state.enabled.at(-1)).toBe(false);
    state.auth = { role: 'user', feature_access: ['monitoring', 'dashboard'] };
    expect(render()).not.toBe('');
    expect(state.enabled.at(-1)).toBe(true);
  });
});
