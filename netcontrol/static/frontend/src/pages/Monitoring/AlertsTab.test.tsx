import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { type MonitoringAlert, monitoringAlertsPath } from '@/api/monitoring';

import { AlertsTab } from './AlertsTab';
import { ROUTE_CHURN, alertsFilter, hostAlertsLink, parseAlertsHost } from './helpers';

// Rendered without a DOM: the offset hook stands in for the pager's last
// click and the Pager mock records the props the tab gives it.
const state = vi.hoisted(() => ({
  offset: 0,
  setOffset: vi.fn(),
  alertArgs: [] as unknown[],
  pager: null as null | Record<string, unknown>,
  alerts: null as null | MonitoringAlert[],
  // The `?host=` parameter the tab was opened with.
  host: null as null | number,
}));

vi.mock('@/lib/useFilterOffset', () => ({ useFilterOffset: () => [state.offset, state.setOffset] }));
vi.mock('@/lib/useLinkedParam', () => ({ useParamFilter: () => [state.host, vi.fn()] }));
vi.mock('@/components/Pager', () => ({
  Pager: (props: Record<string, unknown>) => {
    state.pager = props;
    return null;
  },
}));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ alert: vi.fn(), confirm: vi.fn() }) }));

// Invented alert in the shape of GET /api/monitoring/alerts.
const ALERT: MonitoringAlert = {
  id: 11,
  host_id: 7,
  hostname: 'edge-rtr-02.example.com',
  ip_address: '198.51.100.2',
  metric: ROUTE_CHURN,
  severity: 'warning',
  message: 'Route table changed by 12 routes',
  acknowledged: false,
};

vi.mock('@/api/monitoring', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/api/monitoring')>();
  const idle = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false };
  return {
    ...real,
    useMonitoringAlerts: (q: unknown) => {
      state.alertArgs.push(q);
      return { data: { alerts: state.alerts ?? [ALERT], total: 450 }, isPending: false, error: null };
    },
    useAcknowledgeAlert: () => idle,
    useBulkAcknowledgeAlerts: () => idle,
  };
});

beforeEach(() => {
  state.offset = 0;
  state.setOffset.mockReset();
  state.alertArgs = [];
  state.pager = null;
  state.alerts = null;
  state.host = null;
});

describe('AlertsTab', () => {
  it('asks the server for the open alerts, newest page first', () => {
    const html = renderToStaticMarkup(<AlertsTab />);
    expect(state.alertArgs.at(-1)).toEqual({ acknowledged: false, severity: '', q: '', metric: '', offset: 0 });
    expect(html).toContain('edge-rtr-02.example.com');
    expect(state.pager).toMatchObject({ offset: 0, pageSize: 200, total: 450 });
    (state.pager?.onChange as (o: number) => void)(200);
    expect(state.setOffset).toHaveBeenCalledWith(200);
  });

  it('sends the route churn toggle, search and severity as server filters', () => {
    const filter = alertsFilter({ ackFilter: 'all', severity: 'critical', search: 'edge', routeChurnOnly: true });
    expect(filter).toEqual({ acknowledged: null, severity: 'critical', q: 'edge', metric: ROUTE_CHURN });
    expect(monitoringAlertsPath({ ...filter, limit: 200, offset: 200 })).toBe(
      '/monitoring/alerts?severity=critical&q=edge&metric=route_churn&limit=200&offset=200&with_total=true',
    );
    expect(alertsFilter({ ackFilter: 'ack', severity: '', search: '', routeChurnOnly: false })).toMatchObject({
      acknowledged: true,
      metric: '',
    });
  });

  it('marks an acknowledged alert whose condition is still there, and shows when one cleared', () => {
    state.alerts = [
      { ...ALERT, id: 12, metric: 'cpu', acknowledged: true, acknowledged_by: 'operator', still_active: 1, cleared_at: null },
      { ...ALERT, id: 13, metric: 'memory', acknowledged: true, still_active: 0, cleared_at: '2026-01-02 03:04:05' },
    ];
    const html = renderToStaticMarkup(<AlertsTab />);
    expect(html.match(/Still active/g)).toHaveLength(1);
    expect(html).toContain('Cleared:');
  });

  it('opened on one host (?host=7): asks for its alerts, acknowledged ones too, and names it', () => {
    state.host = 7;
    const html = renderToStaticMarkup(<AlertsTab />);
    expect(state.alertArgs.at(-1)).toEqual({
      acknowledged: null,
      severity: '',
      q: '',
      metric: '',
      host_id: 7,
      offset: 0,
    });
    expect(html).toContain('Host: edge-rtr-02.example.com');
    expect(monitoringAlertsPath({ host_id: 7, acknowledged: null })).toBe('/monitoring/alerts?host_id=7&with_total=true');
  });

  it('reads only a positive host id from the link', () => {
    expect(parseAlertsHost('12')).toBe(12);
    expect(parseAlertsHost(null)).toBeNull();
    expect(parseAlertsHost('0')).toBeNull();
    expect(parseAlertsHost('12x')).toBeNull();
    expect(hostAlertsLink(12)).toBe('/monitoring/alerts?host=12');
  });
});
