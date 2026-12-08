import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { type MonitoringAlert, monitoringAlertsPath } from '@/api/monitoring';

import { AlertsTab } from './AlertsTab';
import {
  ALERT_SOURCES,
  ROUTE_CHURN,
  alertsAckParam,
  alertsFilter,
  alertsSourceLink,
  defaultAlertsAck,
  hostAlertsLink,
  parseAlertsAck,
  parseAlertsChurn,
  parseAlertsHost,
  parseAlertsSeverity,
  parseAlertsSource,
} from './helpers';

// Rendered without a DOM, at a URL: the offset hook stands in for the
// pager's last click and the Pager mock records the props the tab gives it.
const state = vi.hoisted(() => ({
  offset: 0,
  setOffset: vi.fn(),
  alertArgs: [] as unknown[],
  pager: null as null | Record<string, unknown>,
  alerts: null as null | MonitoringAlert[],
}));

vi.mock('@/lib/useFilterOffset', () => ({ useFilterOffset: () => [state.offset, state.setOffset] }));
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

function render(url = '/monitoring/alerts') {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <AlertsTab />
    </MemoryRouter>,
  );
}

// What the tab asks the server for with no filter in the URL.
const OPEN = { acknowledged: false, severity: '', q: '', metric: '', source: '', offset: 0 };

beforeEach(() => {
  state.offset = 0;
  state.setOffset.mockReset();
  state.alertArgs = [];
  state.pager = null;
  state.alerts = null;
});

describe('AlertsTab', () => {
  it('asks the server for the open alerts, newest page first', () => {
    const html = render();
    expect(state.alertArgs.at(-1)).toEqual(OPEN);
    expect(html).toContain('edge-rtr-02.example.com');
    expect(state.pager).toMatchObject({ offset: 0, pageSize: 200, total: 450 });
    (state.pager?.onChange as (o: number) => void)(200);
    expect(state.setOffset).toHaveBeenCalledWith(200);
  });

  it('reads every filter from the URL and shows it in the toolbar', () => {
    const html = render('/monitoring/alerts?q=edge&source=meraki&severity=critical&ack=ack&churn=1');
    expect(state.alertArgs.at(-1)).toEqual({
      acknowledged: true,
      severity: 'critical',
      q: 'edge',
      metric: ROUTE_CHURN,
      source: 'meraki',
      offset: 0,
    });
    expect(html).toContain('value="edge"');
    expect(html).toContain('<option value="meraki" selected="">Meraki</option>');
    expect(html).toContain('<option value="critical" selected="">Critical</option>');
    expect(html).toContain('<option value="ack" selected="">Acknowledged</option>');
    expect(html).toContain('aria-pressed="true"');
  });

  it('ignores values it does not know', () => {
    render('/monitoring/alerts?source=nope&severity=urgent&ack=maybe&churn=yes&host=0');
    expect(state.alertArgs.at(-1)).toEqual(OPEN);
    expect(parseAlertsSource('meraki')).toBe('meraki');
    expect(parseAlertsSource('nope')).toBeNull();
    expect(parseAlertsSeverity('warning')).toBe('warning');
    expect(parseAlertsSeverity('Warning')).toBeNull();
    expect(parseAlertsAck('all')).toBe('all');
    expect(parseAlertsAck(null)).toBeNull();
    expect(parseAlertsChurn('1')).toBe(true);
    expect(parseAlertsChurn('true')).toBeNull();
  });

  it('opens the link of a feed panel on the alerts its integration raised, acknowledged too', () => {
    expect(alertsSourceLink('cato')).toBe('/monitoring/alerts?source=cato&ack=all');
    render(alertsSourceLink('cato'));
    expect(state.alertArgs.at(-1)).toEqual({ ...OPEN, acknowledged: null, source: 'cato' });
  });

  it('sends the route churn toggle, search and severity as server filters', () => {
    const filter = alertsFilter({ ackFilter: 'all', severity: 'critical', search: 'edge', routeChurnOnly: true, source: '' });
    expect(filter).toEqual({ acknowledged: null, severity: 'critical', q: 'edge', metric: ROUTE_CHURN, source: '' });
    expect(monitoringAlertsPath({ ...filter, limit: 200, offset: 200 })).toBe(
      '/monitoring/alerts?severity=critical&q=edge&metric=route_churn&limit=200&offset=200&with_total=true',
    );
    expect(alertsFilter({ ackFilter: 'ack', severity: '', search: '', routeChurnOnly: false, source: '' })).toMatchObject({
      acknowledged: true,
      metric: '',
    });
  });

  it('offers each integration as a source and sends the chosen one to the server', () => {
    const html = render();
    expect(html).toContain('aria-label="Filter by source"');
    expect(html).toContain('All sources');
    expect(ALERT_SOURCES.map((s) => s.key)).toEqual(['meraki', 'cato', 'aws', 'azure', 'topology']);
    for (const s of ALERT_SOURCES) expect(html).toContain(`<option value="${s.key}">${s.label}</option>`);
    const filter = alertsFilter({ ackFilter: 'open', severity: '', search: 'lobby', routeChurnOnly: false, source: 'meraki' });
    expect(monitoringAlertsPath({ ...filter, offset: 0 })).toBe(
      '/monitoring/alerts?acknowledged=false&q=lobby&source=meraki&offset=0&with_total=true',
    );
  });

  it('marks an acknowledged alert whose condition is still there, and shows when one cleared', () => {
    state.alerts = [
      { ...ALERT, id: 12, metric: 'cpu', acknowledged: true, acknowledged_by: 'operator', still_active: 1, cleared_at: null },
      { ...ALERT, id: 13, metric: 'memory', acknowledged: true, still_active: 0, cleared_at: '2026-01-02 03:04:05' },
    ];
    const html = render();
    expect(html.match(/Still active/g)).toHaveLength(1);
    expect(html).toContain('Cleared:');
  });

  it('opened on one host (?host=7): asks for its alerts, acknowledged ones too, and names it', () => {
    const html = render(hostAlertsLink(7));
    expect(state.alertArgs.at(-1)).toEqual({ ...OPEN, acknowledged: null, host_id: 7 });
    expect(html).toContain('Host: edge-rtr-02.example.com');
    expect(monitoringAlertsPath({ host_id: 7, acknowledged: null })).toBe('/monitoring/alerts?host_id=7&with_total=true');
    // An explicit ?ack= wins over the host's default.
    render('/monitoring/alerts?host=7&ack=open');
    expect(state.alertArgs.at(-1)).toEqual({ ...OPEN, host_id: 7 });
  });

  it('defaults the acknowledgement filter by host and keeps the default out of the URL', () => {
    expect(defaultAlertsAck(false)).toBe('open');
    expect(defaultAlertsAck(true)).toBe('all');
    expect(alertsAckParam('open', false)).toBeNull();
    expect(alertsAckParam('all', false)).toBe('all');
    expect(alertsAckParam('all', true)).toBeNull();
    expect(alertsAckParam('open', true)).toBe('open');
  });

  it('reads only a positive host id from the link', () => {
    expect(parseAlertsHost('12')).toBe(12);
    expect(parseAlertsHost(null)).toBeNull();
    expect(parseAlertsHost('0')).toBeNull();
    expect(parseAlertsHost('12x')).toBeNull();
    expect(hostAlertsLink(12)).toBe('/monitoring/alerts?host=12');
  });
});
