import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { type MonitoringAlert, monitoringAlertsPath } from '@/api/monitoring';

import { AlertsTab } from './AlertsTab';
import {
  ALERT_SOURCES,
  ROUTE_CHURN,
  ackAllMatchingMessage,
  alertMatchFilter,
  alertsAckParam,
  alertsEmptyState,
  alertsFilter,
  alertsSourceLink,
  defaultAlertsAck,
  hostAlertsLink,
  offersAckAllMatching,
  parseAlertsAck,
  parseAlertsChurn,
  parseAlertsHost,
  parseAlertsSeverity,
  parseAlertsSource,
} from './helpers';

// Rendered without a DOM, at a URL: the offset hook stands in for the
// pager's last click, the Pager and BusyButton mocks record the props the
// tab gives them (a recorded onClick stands in for a click).
const state = vi.hoisted(() => ({
  offset: 0,
  setOffset: vi.fn(),
  alertArgs: [] as unknown[],
  pager: null as null | Record<string, unknown>,
  alerts: null as null | MonitoringAlert[],
  total: 450,
  buttons: [] as { children?: unknown; onClick?: () => void }[],
  confirm: vi.fn(),
  alert: vi.fn(),
  ackMatching: vi.fn(),
  emptyAction: null as unknown,
  paramSets: [] as [string, unknown][],
}));

vi.mock('@/lib/useFilterOffset', () => ({ useFilterOffset: () => [state.offset, state.setOffset] }));
// Records what the URL filters are set to (a server render navigates nowhere).
vi.mock('@/lib/useLinkedParam', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/lib/useLinkedParam')>();
  return {
    ...real,
    useParamFilter: ((name: string, parse: (v: string | null) => unknown) => {
      const [value] = real.useParamFilter(name, parse);
      return [value, (next: unknown) => state.paramSets.push([name, next])];
    }) as typeof real.useParamFilter,
  };
});
// Keeps the empty state's action, so a test can press it.
vi.mock('@/components/EmptyState', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/components/EmptyState')>();
  return {
    EmptyState: (props: Parameters<typeof real.EmptyState>[0]) => {
      state.emptyAction = props.action;
      return real.EmptyState(props);
    },
  };
});
vi.mock('@/components/Pager', () => ({
  Pager: (props: Record<string, unknown>) => {
    state.pager = props;
    return null;
  },
}));
vi.mock('@/components/BusyButton', () => ({
  BusyButton: (props: { children?: ReactNode; onClick?: () => void }) => {
    state.buttons.push(props);
    return <button type="button">{props.children}</button>;
  },
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ alert: state.alert, confirm: state.confirm }),
}));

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
      return { data: { alerts: state.alerts ?? [ALERT], total: state.total }, isPending: false, error: null };
    },
    useAcknowledgeAlert: () => idle,
    useBulkAcknowledgeAlerts: () => idle,
    useAcknowledgeMatchingAlerts: () => ({ ...idle, mutateAsync: state.ackMatching }),
  };
});

function buttonText(children: unknown): string {
  return Array.isArray(children) ? children.join('') : String(children ?? '');
}

function button(label: string) {
  return state.buttons.find((b) => buttonText(b.children).startsWith(label));
}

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
  state.total = 450;
  state.buttons = [];
  state.confirm.mockReset().mockResolvedValue(true);
  state.alert.mockReset();
  state.ackMatching.mockReset().mockResolvedValue({ ok: true, acknowledged: 449 });
  state.emptyAction = null;
  state.paramSets = [];
});

describe('AlertsTab with nothing to list', () => {
  beforeEach(() => {
    state.alerts = [];
    state.total = 0;
  });

  it('says no alert is unacknowledged, and offers the acknowledged ones', () => {
    const html = render();
    expect(html).toContain('<div class="empty-state-message">No unacknowledged alerts.</div>');
    expect(html).toContain('Acknowledged alerts are not listed here, even while their condition lasts.');
    expect(html).toContain('>Show acknowledged alerts</button>');
    // The button switches the Acknowledgement filter to Acknowledged.
    (state.emptyAction as { props: { onClick: () => void } }).props.onClick();
    expect(state.paramSets).toEqual([['ack', 'ack']]);
  });

  it('keeps the other messages, without the button, once a filter is set', () => {
    for (const url of [
      '/monitoring/alerts?ack=ack',
      '/monitoring/alerts?ack=all',
      '/monitoring/alerts?severity=critical',
      '/monitoring/alerts?host=7&ack=open',
    ]) {
      const html = render(url);
      expect(html).toContain('<div class="empty-state-message">No alerts</div>');
      expect(html).not.toContain('Show acknowledged alerts');
    }
    expect(render('/monitoring/alerts?q=edge')).toContain('No alert matches the search and filters.');
    expect(render('/monitoring/alerts?source=cato')).toContain('No alert matches the search and filters.');
    expect(render('/monitoring/alerts?churn=1')).toContain('No route churn alerts.');
  });

  it('words the empty list from the filters', () => {
    const none = { ackFilter: 'open' as const, severity: '', search: '', source: '', routeChurnOnly: false, hostId: null };
    expect(alertsEmptyState(none)).toEqual({ message: 'No unacknowledged alerts.', showAcknowledged: true });
    expect(alertsEmptyState({ ...none, ackFilter: 'all' })).toEqual({ message: 'No alerts', showAcknowledged: false });
    expect(alertsEmptyState({ ...none, hostId: 7 }).showAcknowledged).toBe(false);
    expect(alertsEmptyState({ ...none, search: 'edge' }).message).toBe('No alert matches the search and filters.');
  });
});

describe('AlertsTab escalation badge', () => {
  it('prints no stray 0 for an alert the server sends as not escalated', () => {
    state.alerts = [{ ...ALERT, escalated: 0 }];
    const html = render();
    expect(html).not.toContain('Escalated');
    // The 0 is not rendered as text next to the alert's name and type.
    expect(html).not.toMatch(/>0</);
    state.alerts = [{ ...ALERT, escalated: 1 }];
    expect(render()).toContain('Escalated');
  });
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
    expect(html).toContain('Device: edge-rtr-02.example.com');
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

  it("links each row's host and metric, and a Details link, to the alert's page", () => {
    const html = render();
    // The host name and metric, then the Details link in the actions.
    expect(html.match(/href="\/monitoring\/alerts\/11"/g)).toHaveLength(2);
    expect(html).toContain('>Details</a>');
    // The checkbox and Acknowledge stay outside the links.
    expect(html).toMatch(/<input type="checkbox" aria-label="Select alert: edge-rtr-02.example.com route_churn"/);
    expect(html).toContain('<button type="button">Acknowledge</button>');
  });

  it('offers to acknowledge every matching alert only when more match than the page shows', () => {
    let html = render();
    expect(html).toContain('Acknowledge page (1)');
    expect(html).toContain('Acknowledge all matching (450)');
    state.total = 1;
    html = render();
    expect(html).not.toContain('Acknowledge all matching');
    state.total = 450;
    // Not with the Acknowledged-only filter; with All, without a count.
    expect(render('/monitoring/alerts?ack=ack')).not.toContain('Acknowledge all matching');
    html = render('/monitoring/alerts?ack=all');
    expect(html).toContain('>Acknowledge all matching</button>');
    expect(offersAckAllMatching('open', 450, 200)).toBe(true);
    expect(offersAckAllMatching('open', 200, 200)).toBe(false);
    expect(offersAckAllMatching('ack', 450, 200)).toBe(false);
  });

  it('confirms with the total, then acknowledges with the filters of the list', async () => {
    // A host's alerts open with All; ack=open asks for the unacknowledged ones, so the count is known.
    render('/monitoring/alerts?host=7&ack=open&q=edge&severity=critical&source=meraki&churn=1');
    button('Acknowledge all matching')?.onClick?.();
    await vi.waitFor(() => expect(state.ackMatching).toHaveBeenCalledTimes(1));
    expect(state.confirm.mock.calls[0][0]).toMatchObject({
      title: 'Acknowledge all matching alerts',
      message: expect.stringContaining('Acknowledge all 450 unacknowledged alerts matching the current filters?'),
      confirmLabel: 'Acknowledge all matching',
    });
    // The same filters the list request sent, without the acknowledgement filter.
    expect(state.ackMatching).toHaveBeenCalledWith({
      host_id: 7,
      severity: 'critical',
      q: 'edge',
      metric: ROUTE_CHURN,
      source: 'meraki',
    });
    await vi.waitFor(() => expect(state.alert).toHaveBeenCalledTimes(1));
    expect(state.alert.mock.calls[0][0]).toMatchObject({ message: '449 alerts were acknowledged.' });
  });

  it('acknowledges nothing when the confirmation is cancelled, and reports a failure', async () => {
    state.confirm.mockResolvedValue(false);
    render();
    button('Acknowledge all matching')?.onClick?.();
    await vi.waitFor(() => expect(state.confirm).toHaveBeenCalledTimes(1));
    expect(state.ackMatching).not.toHaveBeenCalled();

    state.confirm.mockResolvedValue(true);
    state.ackMatching.mockRejectedValue(new Error('Forbidden'));
    state.buttons = [];
    render();
    button('Acknowledge all matching')?.onClick?.();
    await vi.waitFor(() => expect(state.alert).toHaveBeenCalledWith({ message: 'Forbidden', variant: 'error' }));
  });

  it('says plainly when no filter is set, and when the count is not known', () => {
    const none = alertMatchFilter({ severity: '', q: '', metric: '', source: '' });
    expect(none).toEqual({ host_id: null, severity: '', q: '', metric: '', source: '' });
    expect(ackAllMatchingMessage('open', 5123, none)).toBe(
      'Acknowledge all 5,123 unacknowledged alerts? No search or filter is set, so this is every open alert, on every page.',
    );
    expect(ackAllMatchingMessage('all', 5123, { ...none, severity: 'warning' })).toMatch(
      /^Acknowledge every unacknowledged alert matching the current filters\?/,
    );
    expect(ackAllMatchingMessage('open', 201, { ...none, host_id: 7 })).toMatch(
      /^Acknowledge all 201 unacknowledged alerts matching the current filters\?/,
    );
  });
});
