import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { matchFilterBody } from '@/api/monitoring';
import { type MonitoringAlert, monitoringAlertsExportPath, monitoringAlertsPath } from '@/api/monitoring';

import { AlertsTab } from './AlertsTab';
import {
  ALERT_SOURCES,
  ALERT_SOURCE_FILTERS,
  ROUTE_CHURN,
  ackAllMatchingMessage,
  alertMatchFilter,
  alertsAckParam,
  alertsEmptyState,
  alertsFilter,
  alertSourceEntries,
  alertCheckLink,
  alertSubjectLink,
  alertsSourceLink,
  defaultAlertsAck,
  hostAlertsLink,
  metricAlertsLink,
  offersAckAllMatching,
  resolveAllMatchingMessage,
  parseAlertsAck,
  parseAlertsChurn,
  parseAlertsHost,
  parseAlertsMetric,
  parseAlertsOwner,
  parseAlertsSeverity,
  parseAlertsSource,
  parseAlertsSubjectKind,
  parseAlertsSubjectRef,
  ruleAlertsLink,
  subjectAlertsPath,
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
  ackedTotal: 0,
  ackedArgs: null as unknown,
  buttons: [] as { children?: unknown; onClick?: () => void }[],
  confirm: vi.fn(),
  alert: vi.fn(),
  ackMatching: vi.fn(),
  previewResolve: vi.fn(),
  resolveMatching: vi.fn(),
  emptyAction: null as unknown,
  paramSets: [] as [string, unknown][],
}));

// The signed-in user: an administrator unless a test makes them read-only.
const auth = vi.hoisted(() => ({ current: { role: 'admin' } as Record<string, unknown> }));
const READ_ONLY = { role: 'viewer', feature_access: ['monitoring'] };
vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: auth.current }),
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
// A feed's or check's own entries under the list: the mock prints which.
vi.mock('./AlertSourceEntriesPanel', () => ({
  AlertSourceEntriesPanel: ({ entries }: { entries: unknown }) => `source-entries ${JSON.stringify(entries)}`,
}));

// The grouped view (tested in AlertGroups.test.tsx): the mock prints what it is asked.
vi.mock('./AlertGroups', () => ({
  AlertGroups: ({ groupBy }: { groupBy: string }) => `alert-groups ${groupBy}`,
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
    useMonitoringAlerts: (q: { state?: string; limit?: number }) => {
      // The count of acknowledged alerts beside the Open list.
      if (q.state === 'acknowledged' && q.limit === 1) {
        state.ackedArgs = q;
        return { data: { alerts: [], total: state.ackedTotal }, isPending: false, error: null };
      }
      state.alertArgs.push(q);
      return { data: { alerts: state.alerts ?? [ALERT], total: state.total }, isPending: false, error: null };
    },
    useAcknowledgeAlert: () => idle,
    useBulkAcknowledgeAlerts: () => idle,
    useResolveAlert: () => idle,
    useBulkResolveAlerts: () => idle,
    useAcknowledgeMatchingAlerts: () => ({ ...idle, mutateAsync: state.ackMatching }),
    usePreviewResolveMatchingAlerts: () => ({ ...idle, mutateAsync: state.previewResolve }),
    useResolveMatchingAlerts: () => ({ ...idle, mutateAsync: state.resolveMatching }),
    useAlertBulkChanges: () => ({ data: undefined }),
    useUndoAlertBulkChange: () => idle,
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
const OPEN = { state: 'open', severity: '', q: '', metric: '', source: '', offset: 0 };

beforeEach(() => {
  state.offset = 0;
  state.setOffset.mockReset();
  state.alertArgs = [];
  state.pager = null;
  state.alerts = null;
  state.total = 450;
  state.ackedTotal = 0;
  state.ackedArgs = null;
  state.buttons = [];
  state.confirm.mockReset().mockResolvedValue(true);
  state.alert.mockReset();
  state.ackMatching.mockReset().mockResolvedValue({ ok: true, acknowledged: 449 });
  state.previewResolve.mockReset().mockResolvedValue({ matching: 430, max_id: 900 });
  state.resolveMatching.mockReset().mockResolvedValue({ resolved: 430 });
  state.emptyAction = null;
  state.paramSets = [];
  auth.current = { role: 'admin' };
});

describe('AlertsTab with nothing to list', () => {
  beforeEach(() => {
    state.alerts = [];
    state.total = 0;
  });

  it('says no alert is unacknowledged, and offers the acknowledged ones', () => {
    const html = render();
    expect(html).toContain('<div class="empty-state-message">No open alerts.</div>');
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
    expect(alertsEmptyState(none)).toEqual({ message: 'No open alerts.', showAcknowledged: true });
    expect(alertsEmptyState({ ...none, ackFilter: 'all' })).toEqual({ message: 'No alerts', showAcknowledged: false });
    expect(alertsEmptyState({ ...none, hostId: 7 }).showAcknowledged).toBe(false);
    expect(alertsEmptyState({ ...none, search: 'edge' }).message).toBe('No alert matches the search and filters.');
  });
});

describe('AlertsTab count of acknowledged alerts', () => {
  it('shows the count and a link to them beside the open alerts, keeping the other filters', () => {
    state.ackedTotal = 3;
    const html = render('/monitoring/alerts?severity=warning');
    expect(html).toContain('3 acknowledged alerts are not listed here.');
    expect(html).toMatch(/<a href="\/monitoring\/alerts\?severity=warning&amp;ack=ack"[^>]*>Show acknowledged alerts<\/a>/);
    expect(state.ackedArgs).toEqual({ ...OPEN, severity: 'warning', state: 'acknowledged', limit: 1 });
  });

  it('gives an empty open list the link in place of the button', () => {
    state.alerts = [];
    state.total = 0;
    state.ackedTotal = 1;
    const html = render();
    expect(html).toContain('1 acknowledged alert is not listed here.');
    expect(html).toContain('>Show acknowledged alerts</a>');
    expect(html).not.toContain('>Show acknowledged alerts</button>');
  });

  it('shows nothing extra with none acknowledged', () => {
    const html = render();
    expect(html).not.toContain('not listed here');
    expect(html).not.toContain('Show acknowledged alerts');
  });

  it('shows no count on another state filter', () => {
    state.ackedTotal = 3;
    expect(render('/monitoring/alerts?ack=all')).not.toContain('not listed here.');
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

describe('AlertsTab map link', () => {
  it('links an alert with a device to the map zoomed in on it', () => {
    state.alerts = [ALERT];
    expect(render()).toContain('href="/topology?host=7"');
  });

  it('shows no map link for an alert with no device', () => {
    state.alerts = [{ ...ALERT, host_id: null, hostname: null, subject_kind: 'probe', subject_ref: '5', subject_name: 'web check' }];
    expect(render()).not.toContain('/topology?host=');
  });

  it('hides the map link from a user who may not open the map', () => {
    auth.current = READ_ONLY;
    state.alerts = [ALERT];
    const html = render();
    expect(html).toContain('edge-rtr-02.example.com');
    expect(html).not.toContain('/topology?host=');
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
      state: 'acknowledged',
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

  it('offers the list as a CSV file with the same filters, not the page', () => {
    const html = render('/monitoring/alerts?q=edge&source=meraki&severity=critical&ack=ack&offset=200');
    expect(html).toContain(
      'href="/api/monitoring/alerts/export?state=acknowledged&amp;severity=critical&amp;q=edge&amp;source=meraki"',
    );
    expect(html).toContain('download="alerts.csv"');
    expect(html).not.toContain('offset=200"');
    expect(monitoringAlertsExportPath({ host_id: 3, rule_id: 9, unowned: true })).toBe(
      '/api/monitoring/alerts/export?host_id=3&rule_id=9&unowned=true',
    );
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
    expect(state.alertArgs.at(-1)).toEqual({ ...OPEN, state: '', source: 'cato' });
  });

  it('sends the route churn toggle, search and severity as server filters', () => {
    const filter = alertsFilter({ ackFilter: 'all', severity: 'critical', search: 'edge', routeChurnOnly: true, source: '' });
    expect(filter).toEqual({ state: '', severity: 'critical', q: 'edge', metric: ROUTE_CHURN, source: '' });
    expect(monitoringAlertsPath({ ...filter, limit: 200, offset: 200 })).toBe(
      '/monitoring/alerts?severity=critical&q=edge&metric=route_churn&limit=200&offset=200&with_total=true',
    );
    expect(alertsFilter({ ackFilter: 'ack', severity: '', search: '', routeChurnOnly: false, source: '' })).toMatchObject({
      state: 'acknowledged',
      metric: '',
    });
  });

  it('offers each integration as a source and sends the chosen one to the server', () => {
    const html = render();
    expect(html).toContain('aria-label="Filter by source"');
    expect(html).toContain('All sources');
    expect(ALERT_SOURCES.map((s) => s.key)).toEqual(['meraki', 'cato', 'aws', 'azure', 'cisco_sdwan', 'cisco_aci', 'topology']);
    // Every kind of alert of the one list: device, probe, path test, the integrations and the Cato checks.
    expect(ALERT_SOURCE_FILTERS.map((s) => s.key)).toEqual([
      'device',
      'probe',
      'path_test',
      'saved_path',
      'endpoint',
      'meraki',
      'cato',
      'aws',
      'azure',
      'cisco_sdwan',
      'cisco_aci',
      'topology',
      'cato-egress',
      'cato-shared-hosts',
    ]);
    for (const s of ALERT_SOURCE_FILTERS) expect(html).toContain(`<option value="${s.key}">${s.label}</option>`);
    const filter = alertsFilter({ ackFilter: 'open', severity: '', search: 'lobby', routeChurnOnly: false, source: 'meraki' });
    expect(monitoringAlertsPath({ ...filter, offset: 0 })).toBe(
      '/monitoring/alerts?state=open&q=lobby&source=meraki&offset=0&with_total=true',
    );
  });

  it("lists a vendor feed's or Cato check's own entries under the alerts while it is the Source", () => {
    expect(render()).not.toContain('source-entries');
    expect(render('/monitoring/alerts?source=probe')).not.toContain('source-entries');
    expect(render('/monitoring/alerts?source=meraki')).toContain('source-entries {&quot;kind&quot;:&quot;meraki&quot;}');
    expect(render('/monitoring/alerts?source=aws')).toContain('&quot;provider&quot;:&quot;aws&quot;');
    expect(render('/monitoring/alerts?source=cato-egress')).toContain('&quot;check&quot;:&quot;cato-egress&quot;');
    expect(state.alertArgs.at(-1)).toEqual({ ...OPEN, source: 'cato-egress' });
    expect(alertSourceEntries('topology')).toBeNull();
    expect(alertSourceEntries('device')).toBeNull();
    expect(alertSourceEntries('cato')).toEqual({ kind: 'vendor', provider: 'cato' });
    expect(alertSourceEntries('cisco_sdwan')).toEqual({ kind: 'vendor', provider: 'cisco_sdwan' });
    expect(alertSourceEntries('cisco_aci')).toEqual({ kind: 'vendor', provider: 'cisco_aci' });
    expect(alertSourceEntries('cato-shared-hosts')).toEqual({ kind: 'check', check: 'cato-shared-hosts' });
  });

  it('gives each row its state, reason line, since when and the rule as a link', () => {
    state.alerts = [
      {
        ...ALERT,
        metric: 'cpu',
        rule_id: 4,
        rule_name: 'Branch CPU high',
        created_at: '2026-01-02 03:04:05',
        reason: {
          kind: 'alert',
          severity: 'warning',
          since: '2026-01-02 03:04:05',
          message: 'CPU high',
          subject: null,
          alert_id: 11,
          alert_type: 'threshold',
          metric: 'cpu',
          value: 92,
          threshold: 85,
          rule_id: 4,
          rule_name: 'Branch CPU high',
          acknowledged: false,
        },
      },
    ];
    const html = render();
    expect(html).toContain('>Open</span>');
    expect(html).toMatch(/CPU high · [^<]*92[^<]*85[^<]* · since [^<]* · raised by [^<]*Branch CPU high/);
    expect(html).toContain('Since ');
    expect(html).toContain('href="/monitoring/configure?rule=4"');
    expect(html).toContain('>Branch CPU high</a>');
    // No Route history in the row: it opens from the alert page now.
    expect(html).not.toContain('Route history');
  });

  it('links the subject of an alert with no device to its detail', () => {
    state.alerts = [
      { ...ALERT, id: 21, host_id: null, hostname: null, subject_kind: 'path_test', subject_ref: '3', subject_name: 'Branch to DC' },
      { ...ALERT, id: 22, host_id: null, hostname: null, subject_kind: 'vendor_alert', subject_ref: 'azure:abc', subject_name: 'vm-01' },
    ];
    const html = render();
    expect(html).toContain('href="/monitoring/services/path-tests?path_test=3"');
    expect(html).toContain('>Path test Branch to DC</a>');
    expect(html).toContain('href="/monitoring/alerts?source=azure&amp;ack=all"');
    expect(alertSubjectLink({ host_id: 7, subject_kind: '', subject_ref: '' })).toBeNull();
    expect(alertSubjectLink({ host_id: null, subject_kind: 'vendor_alert', subject_ref: 'nobody:1' })).toBeNull();
    expect(alertSubjectLink({ host_id: null, subject_kind: 'probe', subject_ref: '5' })).toBe('/monitoring/services/probes?probe=5');
    expect(alertSubjectLink({ host_id: null, subject_kind: 'probe', subject_ref: '' })).toBe('/monitoring/services/probes');
  });

  it('opens the service, integration entity or Cato check finding of an alert with no host', () => {
    expect(alertSubjectLink({ host_id: null, subject_kind: 'service', subject_ref: '4' })).toBe(
      '/monitoring/services?service=4',
    );
    expect(alertSubjectLink({ host_id: null, subject_kind: 'entity', subject_ref: 'meraki:9:uplink:Q2-AB:wan1' })).toBe(
      '/monitoring/availability/integrations?entity=meraki%3A9%3Auplink%3AQ2-AB%3Awan1',
    );
    expect(alertSubjectLink({ host_id: null, subject_kind: 'entity', subject_ref: 'cato_egress:aws:abc' })).toBe(
      '/monitoring/alerts?source=cato-egress&ack=all',
    );
    expect(
      alertSubjectLink({ host_id: null, subject_kind: 'entity', subject_ref: 'cato_shared_host:shared_host:1:no_route' }),
    ).toBe('/monitoring/alerts?source=cato-shared-hosts&ack=all');
    expect(alertSubjectLink({ host_id: null, subject_kind: 'entity', subject_ref: 'not a key' })).toBeNull();
  });

  it('opens the probe or path test of an alert raised on a device', () => {
    // The row names the device; the check it raised from still opens (seen in MC-19).
    expect(alertSubjectLink({ host_id: 7, subject_kind: 'probe', subject_ref: '5' })).toBeNull();
    expect(alertCheckLink({ subject_kind: 'probe', subject_ref: '5' })).toBe('/monitoring/services/probes?probe=5');
    expect(alertCheckLink({ subject_kind: 'path_test', subject_ref: '3' })).toBe('/monitoring/services/path-tests?path_test=3');
    expect(alertCheckLink({ subject_kind: 'saved_path', subject_ref: '7' })).toBe('/topology?saved_path=7');
    expect(alertCheckLink({ subject_kind: 'endpoint', subject_ref: '00:00:5e:00:53:01' })).toBe(
      '/network-tools/mac?mac=00%3A00%3A5e%3A00%3A53%3A01',
    );
    expect(alertCheckLink({ subject_kind: 'endpoint', subject_ref: 'rule:4' })).toBe('/network-tools/mac?view=new');
    expect(alertCheckLink({ subject_kind: 'vendor_alert', subject_ref: 'meraki:1' })).toBeNull();
    expect(alertCheckLink({ subject_kind: '', subject_ref: '' })).toBeNull();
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
    expect(state.alertArgs.at(-1)).toEqual({ ...OPEN, state: '', host_id: 7 });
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

  it('shows no Acknowledge, selection or bulk action to a read-only user', () => {
    auth.current = READ_ONLY;
    const html = render();
    expect(html).toContain('edge-rtr-02.example.com');
    expect(html).not.toContain('>Acknowledge</button>');
    expect(html).not.toContain('Acknowledge page');
    expect(html).not.toContain('type="checkbox"');
    expect(state.buttons).toEqual([]);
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
      rule_id: null,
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
    expect(none).toEqual({ host_id: null, rule_id: null, severity: '', q: '', metric: '', source: '' });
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

describe('AlertsTab: one rule\'s alerts (Configure > Rules links here)', () => {
  beforeEach(() => {
    state.alertArgs = [];
    state.paramSets = [];
    state.alerts = null;
  });

  it('builds the links and reads their parameters', () => {
    expect(ruleAlertsLink(7)).toBe('/monitoring/alerts?rule=7');
    expect(metricAlertsLink('syslog_link_down')).toBe('/monitoring/alerts?metric=syslog_link_down');
    expect(parseAlertsMetric('trap_custom_4')).toBe('trap_custom_4');
    expect(parseAlertsMetric('meraki wireless')).toBe('meraki wireless');
    expect(parseAlertsMetric('<script>')).toBeNull();
    expect(parseAlertsMetric('x'.repeat(201))).toBeNull();
    expect(parseAlertsMetric(null)).toBeNull();
  });

  it('filters by state and owner, and shows each row\'s owner, state and Resolve', () => {
    auth.current = { role: 'admin', username: 'night-shift' };
    let html = render('/monitoring/alerts?ack=resolved&owner=me');
    expect(state.alertArgs.at(-1)).toMatchObject({ state: 'resolved', owner: 'night-shift' });
    expect(html).toContain('<option value="resolved" selected="">Resolved</option>');
    expect(html).toContain('<option value="me" selected="">Owned by me</option>');
    render('/monitoring/alerts?ack=unresolved&owner=none');
    expect(state.alertArgs.at(-1)).toMatchObject({ state: 'unresolved', unowned: true });
    expect(state.alertArgs.at(-1)).not.toHaveProperty('owner');
    expect(parseAlertsOwner('me')).toBe('me');
    expect(parseAlertsOwner('someone')).toBeNull();
    expect(offersAckAllMatching('resolved', 450, 200)).toBe(false);
    const unowned = alertsFilter({ ackFilter: 'open', severity: '', search: '', routeChurnOnly: false, source: '', owner: 'none' });
    expect(alertMatchFilter(unowned)).toMatchObject({ owner: '' });
    expect(alertMatchFilter(alertsFilter({ ackFilter: 'open', severity: '', search: '', routeChurnOnly: false, source: '' }))).not.toHaveProperty('owner');

    state.alerts = [
      { ...ALERT, id: 21, owner: 'night-shift', state: 'open' },
      { ...ALERT, id: 22, acknowledged: true, acknowledged_by: 'operator', state: 'acknowledged', ack_expires_at: '2026-01-02 05:00:00' },
      { ...ALERT, id: 23, acknowledged: true, state: 'resolved', resolved_by: 'auto-resolved', cleared_at: '2026-01-02 03:04:05' },
    ];
    html = render('/monitoring/alerts?ack=all');
    expect(html).toContain('Owner: night-shift');
    expect(html).toContain('Acknowledged by operator until');
    expect(html).toContain('Resolved by its source');
    // Resolve for the open and the acknowledged alert, not the resolved one.
    expect(html.match(/>Resolve<\/button>/g)).toHaveLength(2);
  });

  it('asks the server for one alert rule\'s alerts by ?rule=, with a chip that clears it', () => {
    state.alerts = [{ ...ALERT, rule_id: 7, rule_name: 'Route churn high' }];
    const html = render('/monitoring/alerts?rule=7');
    expect(state.alertArgs.at(-1)).toMatchObject({ rule_id: 7, state: 'open' });
    expect(html).toContain('Rule: Route churn high');
    expect(monitoringAlertsPath({ rule_id: 7 })).toContain('rule_id=7');
  });

  it('asks the server for a syslog or trap rule\'s alerts by ?metric=', () => {
    const html = render('/monitoring/alerts?metric=syslog_link_down');
    expect(state.alertArgs.at(-1)).toMatchObject({ metric: 'syslog_link_down' });
    expect(html).toContain('Metric: syslog_link_down');
  });

  it('asks the server for the alerts about one thing by ?subject_kind= and ?subject_ref=, with a chip that clears it', () => {
    const html = render('/monitoring/alerts?subject_kind=ap&subject_ref=3&about=ap-lobby&ack=all');
    expect(state.alertArgs.at(-1)).toMatchObject({ subject_kind: 'ap', subject_ref: '3', state: '' });
    expect(html).toContain('About: ap-lobby');
    // The request carries the exact filter, never a name search.
    expect(monitoringAlertsPath({ subject_kind: 'entity', subject_ref: 'cato:1:site:s-9' })).toContain(
      'subject_kind=entity&subject_ref=cato%3A1%3Asite%3As-9',
    );
    // Without its ref (or with an unknown kind) there is no subject filter.
    render('/monitoring/alerts?subject_kind=ap');
    expect(state.alertArgs.at(-1)).not.toHaveProperty('subject_kind');
    render('/monitoring/alerts?subject_kind=bogus&subject_ref=3');
    expect(state.alertArgs.at(-1)).not.toHaveProperty('subject_kind');
    expect(parseAlertsSubjectKind('certificate')).toBe('certificate');
    expect(parseAlertsSubjectKind('host')).toBeNull();
    expect(parseAlertsSubjectRef('scan:12')).toBe('scan:12');
    expect(parseAlertsSubjectRef('a b')).toBeNull();
    expect(parseAlertsSubjectRef('x'.repeat(501))).toBeNull();
    expect(subjectAlertsPath('certificate', 'manual:3', 'VPN portal')).toBe(
      '/monitoring/alerts?subject_kind=certificate&subject_ref=manual%3A3&about=VPN+portal&ack=all',
    );
    expect(alertsEmptyState({ ackFilter: 'all', severity: '', search: '', source: '', routeChurnOnly: false, hostId: null, subject: true }).message).toBe(
      'No alert about this matches the filters.',
    );
  });

  it('carries the subject into Acknowledge all matching', () => {
    const filter = alertsFilter({ ackFilter: 'open', severity: '', search: '', routeChurnOnly: false, source: '' });
    expect(alertMatchFilter({ ...filter, subject_kind: 'service', subject_ref: '4' })).toMatchObject({
      subject_kind: 'service',
      subject_ref: '4',
    });
    expect(alertMatchFilter(filter)).not.toHaveProperty('subject_kind');
  });

  it('carries the rule into Acknowledge all matching, and says when the rule has none open', () => {
    const filter = alertsFilter({ ackFilter: 'open', severity: '', search: '', routeChurnOnly: false, source: '', metric: 'trap_x' });
    expect(filter.metric).toBe('trap_x');
    expect(alertsFilter({ ackFilter: 'open', severity: '', search: '', routeChurnOnly: true, source: '', metric: 'trap_x' }).metric).toBe(
      ROUTE_CHURN,
    );
    expect(alertMatchFilter({ ...filter, rule_id: 7 })).toMatchObject({ rule_id: 7, metric: 'trap_x' });
    expect(ackAllMatchingMessage('open', 300, alertMatchFilter({ ...filter, metric: '', rule_id: 7 }))).toMatch(/matching the current filters/);
    const none = { ackFilter: 'open' as const, severity: '', search: '', source: '', routeChurnOnly: false, hostId: null };
    expect(alertsEmptyState({ ...none, ruleId: 7 })).toEqual({
      message: 'No alert of this rule matches the filters.',
      showAcknowledged: true,
    });
    expect(alertsEmptyState({ ...none, ackFilter: 'all', metric: 'syslog_x' }).showAcknowledged).toBe(false);
  });
});

describe('Resolve all matching', () => {
  it('is offered when more match than the page shows, in every state but Resolved', () => {
    expect(render()).toContain('>Resolve all matching</button>');
    expect(render('/monitoring/alerts?ack=ack')).toContain('>Resolve all matching</button>');
    expect(render('/monitoring/alerts?ack=resolved')).not.toContain('Resolve all matching');
    state.total = 1;
    expect(render()).not.toContain('Resolve all matching');
    state.total = 450;
    auth.current = READ_ONLY;
    expect(render()).not.toContain('Resolve all matching');
  });

  it('counts, confirms with that count, then resolves with the same filters', async () => {
    render('/monitoring/alerts?host=7&ack=all&q=edge');
    button('Resolve all matching')?.onClick?.();
    await vi.waitFor(() => expect(state.resolveMatching).toHaveBeenCalledTimes(1));
    const match = expect.objectContaining({ host_id: 7, q: 'edge', state: '' });
    expect(state.previewResolve).toHaveBeenCalledWith(match);
    expect(state.confirm.mock.calls[0][0].message).toBe(
      'Resolve all 430 open or acknowledged alerts matching the current filters? ' +
        'This covers every page, not only the alerts shown. ' +
        'An alert whose condition is still there opens again at the next check.',
    );
    expect(state.resolveMatching).toHaveBeenCalledWith(expect.objectContaining({ host_id: 7, q: 'edge', max_id: 900 }));
  });

  it('changes nothing when cancelled or when there is nothing to resolve', async () => {
    state.confirm.mockResolvedValue(false);
    render();
    button('Resolve all matching')?.onClick?.();
    await vi.waitFor(() => expect(state.confirm).toHaveBeenCalledTimes(1));
    state.previewResolve.mockResolvedValue({ matching: 0, max_id: 0 });
    button('Resolve all matching')?.onClick?.();
    await vi.waitFor(() => expect(state.alert).toHaveBeenCalledTimes(1));
    expect(state.confirm).toHaveBeenCalledTimes(1);
    expect(state.resolveMatching).not.toHaveBeenCalled();
  });

  it('sends the thing the list is narrowed to in the request of both actions', () => {
    expect(matchFilterBody({ subject_kind: 'service', subject_ref: '4' })).toMatchObject({
      subject_kind: 'service',
      subject_ref: '4',
    });
    expect(matchFilterBody({})).not.toHaveProperty('subject_kind');
  });

  it('words one alert and an unfiltered list', () => {
    const none = alertMatchFilter(
      alertsFilter({ ackFilter: 'open', severity: '', search: '', routeChurnOnly: false, source: '' }),
    );
    expect(resolveAllMatchingMessage('open', 1, none)).toMatch(/^Resolve 1 open alert\? No search or filter is set/);
    expect(resolveAllMatchingMessage('ack', 2, { ...none, subject_kind: 'service', subject_ref: '4' })).toMatch(
      /^Resolve all 2 acknowledged alerts matching the current filters\?/,
    );
  });
});

describe('AlertsTab grouped', () => {
  it('shows the groups instead of the list, with no action on the list', () => {
    const html = render('/monitoring/alerts?group_by=site');
    expect(html).toContain('alert-groups site');
    expect(html).not.toContain('edge-rtr-02.example.com');
    expect(button('Resolve all matching')).toBeUndefined();
  });

  it('lists an opened group under a chip, asking the server for that group', () => {
    const html = render('/monitoring/alerts?group_by=site&group_key=7&group_name=Depot');
    expect(html).not.toContain('alert-groups');
    expect(html).toContain('edge-rtr-02.example.com');
    expect(html).toContain('Site: Depot');
    expect(state.alertArgs.at(-1)).toMatchObject({ group_by: 'site', group_key: '7', state: 'open' });
  });

  it('ignores a grouping it does not know', () => {
    expect(render('/monitoring/alerts?group_by=owner&group_key=x')).toContain('edge-rtr-02.example.com');
    expect(state.alertArgs.at(-1)).not.toHaveProperty('group_by');
  });
});
