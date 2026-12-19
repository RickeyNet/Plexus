// Custom dashboard panels, rendered without a DOM with invented data: a
// `$host` panel asks for the variable's default before a host is picked, an
// edit keeps the panel's group and place, and a panel refreshes on the
// Dashboard's interval.
import { isValidElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { DASHBOARD_REFRESH_MS, type DashboardPanel } from '@/api/dashboard';

import { alertListQuery, dashboardVariableValues, panelExtraMetrics, panelMetricOptions, panelQueryJson, rankHosts, resolvePanelValue, statusPanelDevices, TEXT_PANEL_MAX_LENGTH, textPanelText, topListLimit } from './helpers';
import { Panel } from './Panel';
import { PanelModal } from './PanelModal';

const state = vi.hoisted(() => ({
  metricArgs: [] as Record<string, unknown>[],
  extraArgs: [] as Record<string, unknown>[],
  series: [] as { name: string; data: { time: string; value: number }[] }[][],
  extraItems: {} as Record<string, unknown[]>,
  extraStatus: {} as Record<string, { isPending?: boolean; error?: Error }>,
  mainStatus: { isPending: false, error: null as Error | null },
  annotationArgs: [] as Record<string, unknown>[],
  update: vi.fn(),
  create: vi.fn(),
  form: null as unknown,
  items: [] as unknown[],
  truncated: false,
  alertArgs: [] as Record<string, unknown>[],
  alerts: { alerts: [] as unknown[], total: 0 },
  alertsError: null as Error | null,
  alertsKeepRows: false,
  dashboardArgs: [] as unknown[][],
  dashboard: { data: undefined as unknown, isPending: false, error: null as Error | null },
}));

vi.mock('@/api/dashboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/dashboard')>()),
  useMetricsQuery: (args: Record<string, unknown>) => {
    state.metricArgs.push(args);
    return { data: { data: state.items, truncated: state.truncated }, ...state.mainStatus };
  },
  useExtraMetricsQueries: (metrics: string[], args: Record<string, unknown>) => {
    state.extraArgs.push({ metrics, ...args });
    return metrics.map((m) => ({ data: { data: state.extraItems[m] ?? [] }, ...state.extraStatus[m] }));
  },
  useAnnotations: (args: Record<string, unknown>) => {
    state.annotationArgs.push(args);
    return { data: [], isPending: false, error: null };
  },
  useDashboard: (...args: unknown[]) => {
    state.dashboardArgs.push(args);
    return state.dashboard;
  },
  useCreatePanel: () => ({ isPending: false, mutate: state.create }),
  useUpdatePanel: () => ({ isPending: false, mutate: state.update }),
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useMonitoringAlerts: (args: Record<string, unknown>) => {
    state.alertArgs.push(args);
    return { data: state.alertsError && !state.alertsKeepRows ? undefined : state.alerts, isPending: false, error: state.alertsError };
  },
}));
vi.mock('@/pages/Monitoring/useCustomMetricOptions', () => ({ useCustomMetricOptions: () => [] }));
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: (props: { series: { name: string; data: { time: string; value: number }[] }[] }) => {
    state.series.push(props.series);
    return null;
  },
  BarChart: () => null,
  GaugeChart: () => null,
  HeatmapChart: () => null,
}));
// Rendered in place; the form is kept so a test can submit it.
vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, children }: { isOpen: boolean; children: ReactNode }) => {
    state.form = children;
    return isOpen ? <div role="dialog">{children}</div> : null;
  },
}));

// An invented panel charting one group's CPU for the picked host.
const PANEL: DashboardPanel = {
  id: 9,
  dashboard_id: 2,
  title: 'Branch CPU',
  chart_type: 'line',
  metric_query_json: JSON.stringify({ metric: 'cpu_percent', host: '$host', group: '4' }),
  grid_x: 6,
  grid_y: 8,
  grid_w: 6,
  grid_h: 4,
};

function renderPanel(variables: Record<string, string>, panel = PANEL) {
  return renderToStaticMarkup(
    <MemoryRouter>
      <Panel panel={panel} variables={variables} range="6h" editing={false} onEdit={() => {}} onDelete={() => {}} />
    </MemoryRouter>,
  );
}

function submit() {
  const form = state.form;
  if (!isValidElement(form)) throw new Error('no form rendered');
  (form.props as { onSubmit: (e: { preventDefault: () => void }) => void }).onSubmit({ preventDefault: () => {} });
}

beforeEach(() => {
  state.metricArgs = [];
  state.extraArgs = [];
  state.series = [];
  state.extraItems = {};
  state.extraStatus = {};
  state.mainStatus = { isPending: false, error: null };
  state.annotationArgs = [];
  state.update.mockReset();
  state.create.mockReset();
  state.form = null;
  state.items = [];
  state.truncated = false;
  state.alertArgs = [];
  state.alerts = { alerts: [], total: 0 };
  state.alertsError = null;
  state.alertsKeepRows = false;
  state.dashboard = { data: undefined, isPending: false, error: null };
});

describe('dashboard variables', () => {
  it('gives each variable the value picked, else its default, else every host or group', () => {
    const vars = [
      { name: 'host', type: 'host' as const, default: '*' },
      { name: 'group', type: 'group' as const, default: '4' },
      { name: 'site', type: 'group' as const },
    ];
    expect(dashboardVariableValues(vars, {})).toEqual({ host: '*', group: '4', site: '*' });
    expect(dashboardVariableValues(vars, { host: '7' })).toEqual({ host: '7', group: '4', site: '*' });
  });

  it('never leaves a $name in a value', () => {
    expect(resolvePanelValue('$host', { host: '7' }, '*')).toBe('7');
    expect(resolvePanelValue('$host', {}, '*')).toBe('*');
    expect(resolvePanelValue('', { host: '7' }, '*')).toBe('*');
    expect(resolvePanelValue(undefined, {}, 'cpu_percent')).toBe('cpu_percent');
    expect(resolvePanelValue('12', {}, '*')).toBe('12');
  });

  it('asks a $host panel for the default before a host is picked, then for the host', () => {
    renderPanel(dashboardVariableValues([{ name: 'host', type: 'host', default: '*' }], {}));
    expect(state.metricArgs.at(-1)).toMatchObject({ metric: 'cpu_percent', host: '*', group: 4 });
    renderPanel(dashboardVariableValues([{ name: 'host', type: 'host', default: '*' }], { host: '7' }));
    expect(state.metricArgs.at(-1)).toMatchObject({ host: '7' });
    expect(state.annotationArgs.at(-1)).toMatchObject({ host: '7' });
    // A dashboard with no host variable: every host, not a literal $host.
    renderPanel({});
    expect(state.metricArgs.at(-1)).toMatchObject({ host: '*' });
  });
});

describe('custom panel refresh', () => {
  it('refreshes the chart and its markers on the Dashboard interval', () => {
    renderPanel({ host: '*' });
    expect(state.metricArgs.at(-1)).toMatchObject({ refetchInterval: DASHBOARD_REFRESH_MS });
    expect(state.annotationArgs.at(-1)).toMatchObject({ refetchInterval: DASHBOARD_REFRESH_MS, enabled: true });
    // No markers on a gauge, so nothing to refresh for them.
    renderPanel({ host: '*' }, { ...PANEL, chart_type: 'gauge' });
    expect(state.metricArgs.at(-1)).toMatchObject({ refetchInterval: DASHBOARD_REFRESH_MS });
    expect(state.annotationArgs.at(-1)).toMatchObject({ refetchInterval: false, enabled: false });
  });
});

describe('panel form', () => {
  it("keeps a panel's group and place on the grid when it is edited", () => {
    renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={PANEL} />);
    submit();
    expect(state.update).toHaveBeenCalledTimes(1);
    const { panelId, data } = state.update.mock.calls[0][0] as { panelId: number; data: Record<string, unknown> };
    expect(panelId).toBe(9);
    expect(JSON.parse(data.metric_query_json as string)).toEqual({ metric: 'cpu_percent', host: '$host', group: '4' });
    expect(data).not.toHaveProperty('grid_x');
    expect(data).not.toHaveProperty('grid_y');
  });

  it('starts a new panel at the top left with every host', () => {
    renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} />);
    submit();
    const data = state.create.mock.calls[0][0] as Record<string, unknown>;
    expect(data).toMatchObject({ grid_x: 0, grid_y: 0, title: 'Untitled' });
    expect(JSON.parse(data.metric_query_json as string)).toEqual({ metric: 'cpu_percent', host: '*' });
  });

  it('writes the form over the stored query', () => {
    expect(JSON.parse(panelQueryJson('{"metric":"a","host":"1","group":"3"}', 'mem_percent', ' '))).toEqual({
      metric: 'mem_percent',
      host: '*',
      group: '3',
    });
    expect(JSON.parse(panelQueryJson('not json', '', '5'))).toEqual({ metric: 'cpu_percent', host: '5' });
  });
});

// Invented samples: three hosts, two of them with several samples.
const SAMPLES = [
  { host_id: 1, hostname: 'edge-a', sampled_at: '2026-01-01T00:00:00', value: 10 },
  { host_id: 1, hostname: 'edge-a', sampled_at: '2026-01-01T00:05:00', value: 30 },
  { host_id: 2, hostname: 'edge-b', sampled_at: '2026-01-01T00:00:00', value: 90 },
  { host_id: 3, hostname: 'edge-c', sampled_at: '2026-01-01T00:00:00', value: 55 },
  { host_id: 4, hostname: 'edge-d', sampled_at: '2026-01-01T00:00:00', value: null },
];

describe('top list panel', () => {
  it('ranks hosts by their mean, highest or lowest first, cut to the limit', () => {
    expect(rankHosts(SAMPLES as never, 10).map((r) => [r.name, r.value])).toEqual([
      ['edge-b', 90],
      ['edge-c', 55],
      ['edge-a', 20],
    ]);
    expect(rankHosts(SAMPLES as never, 2, 'asc').map((r) => r.name)).toEqual(['edge-a', 'edge-c']);
    expect(rankHosts(SAMPLES as never, 1).map((r) => r.name)).toEqual(['edge-b']);
  });

  it('keeps the limit between 1 and 25 and falls back to 10', () => {
    expect([topListLimit(0), topListLimit('x'), topListLimit(3), topListLimit(99), topListLimit(undefined)]).toEqual([10, 10, 3, 25, 10]);
  });

  it('says so when the server cut the oldest samples, and stays quiet otherwise', () => {
    state.items = SAMPLES;
    const panel = { ...PANEL, chart_type: 'toplist', metric_query_json: JSON.stringify({ metric: 'cpu_percent', host: '*' }) };
    expect(renderPanel({}, panel)).not.toContain('oldest were left out');
    state.truncated = true;
    expect(renderPanel({}, panel)).toContain('oldest were left out');
  });

  it('draws the ranked rows of the panel, scoped to its group', () => {
    state.items = SAMPLES;
    const panel = {
      ...PANEL,
      chart_type: 'toplist',
      metric_query_json: JSON.stringify({ metric: 'cpu_percent', host: '*', group: '4', limit: 2, order: 'desc' }),
    };
    const html = renderPanel({}, panel);
    expect(state.metricArgs.at(-1)).toMatchObject({ host: '*', group: 4 });
    expect(state.annotationArgs.at(-1)).toMatchObject({ enabled: false });
    expect(html.indexOf('edge-b')).toBeGreaterThan(-1);
    expect(html.indexOf('edge-b')).toBeLessThan(html.indexOf('edge-c'));
    expect(html).not.toContain('edge-a');
  });

  it('saves the type, group, limit and rank, and loads them again on edit', () => {
    renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={null} />);
    // A new panel: set through the stored query a saved panel reloads from.
    const saved = panelQueryJson(undefined, 'cpu_percent', '*', { group: '4', limit: 5, order: 'asc' });
    expect(JSON.parse(saved)).toEqual({ metric: 'cpu_percent', host: '*', group: '4', limit: 5, order: 'asc' });
    state.update.mockReset();
    const panel = { ...PANEL, chart_type: 'toplist', metric_query_json: saved };
    renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={panel} />);
    submit();
    const { data } = state.update.mock.calls[0][0] as { data: Record<string, unknown> };
    expect(data.chart_type).toBe('toplist');
    expect(JSON.parse(data.metric_query_json as string)).toEqual({ metric: 'cpu_percent', host: '*', group: '4', limit: 5, order: 'asc' });
  });

  it('clears the group when the field is emptied', () => {
    expect(JSON.parse(panelQueryJson('{"group":"4","metric":"m"}', 'm', '*', { group: ' ' }))).toEqual({ metric: 'm', host: '*' });
  });
});

describe('alert list panel', () => {
  const ALERT_PANEL = {
    ...PANEL,
    chart_type: 'alertlist',
    metric_query_json: JSON.stringify({ host: '$host', severity: 'critical', state: 'open', limit: 5 }),
  };

  it('asks only for its own severity, state, host and row count, and no metric samples', () => {
    renderPanel({ host: '7' }, ALERT_PANEL);
    expect(state.alertArgs.at(-1)).toEqual({ host_id: 7, severity: 'critical', state: 'open', limit: 5 });
    expect(state.metricArgs.at(-1)).toMatchObject({ enabled: false });
    expect(state.annotationArgs.at(-1)).toMatchObject({ enabled: false });
  });

  it('reads every host for * and falls back to unresolved alerts, every severity, 10 rows', () => {
    expect(alertListQuery({}, '*')).toEqual({ host_id: null, severity: '', state: 'unresolved', limit: 10 });
    expect(alertListQuery({ severity: 'bogus', state: 'bogus', limit: 99 }, 'edge')).toEqual({
      host_id: null,
      severity: '',
      state: 'unresolved',
      limit: 25,
    });
  });

  it('lists the configured alerts with links to the device and the alert', () => {
    state.alerts = {
      alerts: [
        { id: 31, host_id: 2, hostname: 'edge-b', severity: 'critical', message: 'Interface down', metric: 'if_status', acknowledged: false },
        { id: 32, host_id: null, subject_name: 'probe-x', severity: 'warning', message: 'Probe slow', metric: 'probe', acknowledged: false },
      ],
      total: 9,
    };
    const html = renderPanel({}, ALERT_PANEL);
    expect(html).toContain('Interface down');
    expect(html).toContain('edge-b');
    expect(html).toContain('probe-x');
    expect(html).toContain('/alerts/31');
    expect(html).toContain('Showing 2 of 9');
  });

  it('says so when no alert matches', () => {
    expect(renderPanel({}, ALERT_PANEL)).toContain('No alerts');
  });

  it('reports a failed first load', () => {
    state.alertsError = new Error('boom');
    expect(renderPanel({}, ALERT_PANEL)).toContain('Failed to load: boom');
  });

  it('keeps the rows on screen when a later reload fails', () => {
    state.alerts = {
      alerts: [{ id: 31, host_id: 2, hostname: 'edge-b', severity: 'critical', message: 'Interface down', metric: 'if_status', acknowledged: false }],
      total: 1,
    };
    state.alertsError = new Error('boom');
    state.alertsKeepRows = true;
    const html = renderPanel({}, ALERT_PANEL);
    expect(html).toContain('Interface down');
    expect(html).not.toContain('Failed to load');
  });

  it('labels an alert without a message by its metric, never "undefined"', () => {
    state.alerts = { alerts: [{ id: 33, host_id: 2, hostname: 'edge-b', severity: 'warning', message: '', metric: 'cpu_percent', acknowledged: false }], total: 1 };
    const html = renderPanel({}, ALERT_PANEL);
    expect(html).toContain('Open the alert on edge-b: cpu_percent');
    expect(html).not.toContain('undefined');
  });

  it('saves the type, severity, state and row count, and loads them again on edit', () => {
    const saved = panelQueryJson(undefined, 'cpu_percent', '*', { severity: 'warning', state: 'resolved', limit: 7 });
    expect(JSON.parse(saved)).toEqual({ metric: 'cpu_percent', host: '*', severity: 'warning', state: 'resolved', limit: 7 });
    renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={{ ...PANEL, chart_type: 'alertlist', metric_query_json: saved }} />);
    submit();
    const { data } = state.update.mock.calls[0][0] as { data: Record<string, unknown> };
    expect(data.chart_type).toBe('alertlist');
    expect(JSON.parse(data.metric_query_json as string)).toMatchObject({ severity: 'warning', state: 'resolved', limit: 7 });
  });
});

describe('text panel', () => {
  // Markup, a variable and a link, as someone might type them into a note.
  const NOTE = '<script>alert(1)</script> <b>bold</b> $host [x](javascript:alert(1))\nline two  indented';
  const TEXT_PANEL = { ...PANEL, chart_type: 'text', metric_query_json: JSON.stringify({ text: NOTE }) };

  it('reads no samples, devices or alerts', () => {
    renderPanel({}, TEXT_PANEL);
    expect(state.metricArgs.at(-1)).toMatchObject({ enabled: false });
    expect(state.annotationArgs.at(-1)).toMatchObject({ enabled: false });
  });

  it('shows the saved text as plain text: markup is escaped, a variable is not replaced', () => {
    const html = renderPanel({ host: '7' }, TEXT_PANEL);
    expect(html).not.toContain('<script>');
    expect(html).not.toContain('<b>');
    expect(html).toContain('&lt;script&gt;alert(1)&lt;/script&gt;');
    expect(html).toContain('&lt;b&gt;bold&lt;/b&gt; $host [x](javascript:alert(1))');
    expect(html).toContain('line two  indented');
  });

  it('shows nothing for a panel saved without text, and cuts a long one', () => {
    expect(textPanelText(undefined)).toBe('');
    expect(textPanelText(42)).toBe('');
    expect(textPanelText('a'.repeat(TEXT_PANEL_MAX_LENGTH + 5))).toHaveLength(TEXT_PANEL_MAX_LENGTH);
    expect(renderPanel({}, { ...TEXT_PANEL, metric_query_json: '{}' })).toContain('aria-label="Panel text"');
  });

  it('saves the text as typed and loads it again on edit', () => {
    renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={TEXT_PANEL} />);
    expect(renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={TEXT_PANEL} />)).toContain('&lt;script&gt;alert(1)&lt;/script&gt;');
    submit();
    const { data } = state.update.mock.calls[0][0] as { data: Record<string, unknown> };
    expect(data.chart_type).toBe('text');
    expect(JSON.parse(data.metric_query_json as string).text).toBe(NOTE);
  });
});

describe('status panel', () => {
  const STATUS_PANEL = {
    ...PANEL,
    chart_type: 'status',
    metric_query_json: JSON.stringify({ host: '*', group: '4', limit: 5 }),
  };
  // Invented devices as the summary returns them (every one polled): one down, one healthy, one with no health known, one in another group.
  const DEVICES = [
    { host_id: 1, hostname: 'edge-a', group_id: 4, poll_status: 'ok', cpu_percent: 10 },
    { host_id: 2, hostname: 'edge-b', group_id: 4, poll_status: 'error' },
    { host_id: 3, hostname: 'edge-c', group_id: 4, poll_status: 'ok', icmp_alive: false },
    { host_id: 4, hostname: 'core-d', group_id: 5, poll_status: 'ok', cpu_percent: 95 },
  ];

  it('reads device status, not metric samples, and refreshes on the Dashboard interval', () => {
    state.dashboardArgs.length = 0;
    renderPanel({}, STATUS_PANEL);
    // The shared summary hook, with its defaults: it carries DASHBOARD_REFRESH_MS (see api/dashboardRefresh.test.ts).
    expect(state.dashboardArgs.at(-1)).toEqual([]);
    expect(state.metricArgs.at(-1)).toMatchObject({ enabled: false });
    expect(state.annotationArgs.at(-1)).toMatchObject({ enabled: false });
  });

  it('shows the current status of the saved group and counts a polled device with no health known as Unknown', () => {
    state.dashboard.data = { device_health: DEVICES };
    const html = renderPanel({}, STATUS_PANEL);
    expect(html).toContain('edge-a');
    expect(html).toContain('edge-b');
    expect(html).toContain('edge-c');
    expect(html).not.toContain('core-d');
    const view = statusPanelDevices(DEVICES, '*', '4', 5);
    expect(view.counts).toMatchObject({ down: 1, healthy: 1, unknown: 1, critical: 0 });
    // Worst first: down, then unknown, then healthy.
    expect(view.rows.map((r) => [r.device.hostname, r.status])).toEqual([
      ['edge-b', 'down'],
      ['edge-c', 'unknown'],
      ['edge-a', 'healthy'],
    ]);
  });

  it('lists a device never polled as Unknown, also when it is the only one in the panel', () => {
    state.dashboard.data = { device_health: DEVICES, unpolled_devices: [{ host_id: 9, hostname: 'new-e', group_id: 7 }] };
    const html = renderPanel({}, { ...STATUS_PANEL, metric_query_json: JSON.stringify({ host: '*', group: '7', limit: 5 }) });
    expect(html).toContain('new-e');
    expect(html).not.toContain('No devices');
    const view = statusPanelDevices([{ host_id: 9, hostname: 'new-e', group_id: 7 }], '*', '7', 5);
    expect(view.counts.unknown).toBe(1);
  });

  it('keeps one host, cuts to the limit and falls back to every device', () => {
    expect(statusPanelDevices(DEVICES, '2', null, 5).rows.map((r) => r.device.hostname)).toEqual(['edge-b']);
    const cut = statusPanelDevices(DEVICES, '*', null, 2);
    expect([cut.total, cut.rows.length]).toEqual([4, 2]);
    expect(statusPanelDevices(DEVICES, 'edge', '*', undefined).total).toBe(4);
  });

  it('says so when no device matches or none is known yet', () => {
    state.dashboard.data = { device_health: DEVICES };
    expect(renderPanel({ host: '99' }, { ...STATUS_PANEL, metric_query_json: JSON.stringify({ host: '$host' }) })).toContain('No devices');
    state.dashboard.data = { device_health: [] };
    expect(renderPanel({}, STATUS_PANEL)).toContain('No devices');
    // No device_health key at all: the account may lack the monitoring feature.
    state.dashboard.data = {};
    expect(renderPanel({}, STATUS_PANEL)).toContain('may not be allowed to see device health');
  });

  it('reports a failed first load', () => {
    state.dashboard = { data: undefined, isPending: false, error: new Error('boom') };
    expect(renderPanel({}, STATUS_PANEL)).toContain('Failed to load: boom');
  });

  it('saves the type, group and device count, and loads them again on edit', () => {
    renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={STATUS_PANEL} />);
    submit();
    const { data } = state.update.mock.calls[0][0] as { data: Record<string, unknown> };
    expect(data.chart_type).toBe('status');
    expect(JSON.parse(data.metric_query_json as string)).toMatchObject({ host: '*', group: '4', limit: 5 });
    expect(JSON.parse(data.metric_query_json as string)).not.toHaveProperty('severity');
  });
});

describe('metric picker', () => {
  it('lists readable metrics, custom ones and an older panel\'s own metric once each', () => {
    const opts = panelMetricOptions([{ value: 'custom_x', label: 'Custom X' }, { value: 'cpu_percent', label: 'dup' }], 'legacy_metric');
    expect(opts[0]).toEqual({ value: 'cpu_percent', label: 'CPU usage (%) (cpu_percent)' });
    expect(opts.filter((o) => o.value === 'cpu_percent')).toHaveLength(1);
    expect(opts.map((o) => o.value)).toEqual(expect.arrayContaining(['custom_x', 'legacy_metric']));
    expect(panelMetricOptions([], 'memory_percent').filter((o) => o.value === 'memory_percent')).toHaveLength(1);
  });

  it('lists the interface error and packet-rate metrics the graph templates suggest', () => {
    const values = panelMetricOptions([], '').map((o) => o.value);
    expect(values).toEqual(expect.arrayContaining([
      'if_in_crc_errors_rate', 'if_in_broadcast_pkts_rate', 'if_out_broadcast_pkts_rate',
      'if_in_multicast_pkts_rate', 'if_out_multicast_pkts_rate',
    ]));
  });

  it('shows a select with the panel metric chosen, and an older metric stays selectable and saved', () => {
    const old = { ...PANEL, metric_query_json: JSON.stringify({ metric: 'legacy_metric', host: '*' }) };
    const html = renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={old} />);
    expect(html).toMatch(/<select[^>]*id="[^"]*-metric"/);
    expect(html).toContain('<option value="legacy_metric" selected="">legacy_metric</option>');
    submit();
    const { data } = state.update.mock.calls.at(-1)![0] as { data: Record<string, unknown> };
    expect(JSON.parse(data.metric_query_json as string)).toMatchObject({ metric: 'legacy_metric' });
  });

  it('selects a readable metric for a panel that stored a single metric', () => {
    const html = renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={PANEL} />);
    expect(html).toContain('value="cpu_percent" selected=""');
  });
});

describe('several metrics per panel', () => {
  const two = { ...PANEL, metric_query_json: JSON.stringify({ metric: 'cpu_percent', metrics: ['memory_percent'], host: '*', group: '4' }) };

  it('keeps extra metrics tidy: trimmed, once each, never the first metric, at most three; a legacy or malformed value gives none', () => {
    expect(panelExtraMetrics({ metric: 'cpu_percent' })).toEqual([]);
    expect(panelExtraMetrics({ metric: 'cpu_percent', metrics: 'x' as unknown as string[] })).toEqual([]);
    expect(panelExtraMetrics({ metric: 'cpu_percent', metrics: [' a ', 'a', 'cpu_percent', '', 5 as unknown as string, 'b', 'c', 'd'] })).toEqual(['a', 'b', 'c']);
  });

  it('draws one more series set for the second metric, asking for the same host, group and range', () => {
    state.items = [{ host_id: 1, hostname: 'sw1', value: 1, sampled_at: '2026-01-01T00:00:00Z' }];
    state.extraItems = { memory_percent: [{ host_id: 1, hostname: 'sw1', value: 2, sampled_at: '2026-01-01T00:00:00Z' }] };
    renderPanel({}, two);
    expect(state.extraArgs.at(-1)).toMatchObject({ metrics: ['memory_percent'], host: '*', group: 4, enabled: true });
    // The chart gets one series per host and metric, named by both.
    expect(state.series.at(-1)).toEqual([
      { name: 'sw1 · cpu_percent', data: [{ time: '2026-01-01T00:00:00Z', value: 1 }] },
      { name: 'sw1 · memory_percent', data: [{ time: '2026-01-01T00:00:00Z', value: 2 }] },
    ]);
  });

  it('charts a later metric when the first has no samples, and names one that failed or is loading', () => {
    state.items = [];
    state.extraItems = { memory_percent: [{ host_id: 1, hostname: 'sw1', value: 2, sampled_at: '2026-01-01T00:00:00Z' }] };
    expect(renderPanel({}, two)).not.toContain('No data');
    expect(state.series.at(-1)).toEqual([{ name: 'sw1 · memory_percent', data: [{ time: '2026-01-01T00:00:00Z', value: 2 }] }]);
    state.items = [{ host_id: 1, hostname: 'sw1', value: 1, sampled_at: '2026-01-01T00:00:00Z' }];
    state.extraItems = {};
    state.extraStatus = { memory_percent: { error: new Error('boom') } };
    expect(renderPanel({}, two)).toContain('memory_percent: failed to load');
    state.extraStatus = { memory_percent: { isPending: true } };
    expect(renderPanel({}, two)).toContain('memory_percent: loading');
  });

  it('names an extra metric whose refresh failed even while it still holds old samples', () => {
    const row = [{ host_id: 1, hostname: 'sw1', value: 1, sampled_at: '2026-01-01T00:00:00Z' }];
    state.items = row;
    state.extraItems = { memory_percent: row };
    state.extraStatus = { memory_percent: { error: new Error('boom') } };
    expect(renderPanel({}, two)).toContain('memory_percent: failed to load');
  });

  it('shows Failed to load for a single-metric panel whose refresh failed over loaded rows', () => {
    state.items = [{ host_id: 1, hostname: 'sw1', value: 1, sampled_at: '2026-01-01T00:00:00Z' }];
    state.mainStatus = { isPending: false, error: new Error('refresh down') };
    expect(renderPanel({})).toContain('Failed to load: refresh down');
    expect(renderPanel({}, { ...PANEL, chart_type: 'gauge' })).toContain('Failed to load: refresh down');
  });

  it('shows No data only when every metric is empty, and the error when every metric failed', () => {
    state.items = [];
    expect(renderPanel({}, two)).toContain('No data');
    state.mainStatus = { isPending: false, error: new Error('main down') };
    state.extraStatus = { memory_percent: { error: new Error('extra down') } };
    expect(renderPanel({}, two)).toContain('Failed to load: main down');
  });

  it('asks for no extra metric on a legacy single-metric panel or on a chart type that has one metric', () => {
    state.items = [{ host_id: 1, hostname: 'sw1', value: 1, sampled_at: '2026-01-01T00:00:00Z' }];
    renderPanel({});
    expect(state.extraArgs.at(-1)).toMatchObject({ metrics: [], enabled: false });
    // A legacy panel's one series keeps the bare host name.
    expect(state.series.at(-1)).toEqual([{ name: 'sw1', data: [{ time: '2026-01-01T00:00:00Z', value: 1 }] }]);
    renderPanel({}, { ...two, chart_type: 'bar' });
    expect(state.extraArgs.at(-1)).toMatchObject({ metrics: [] });
  });

  it('shows the second metric in the editor and saves it, keeping the group', () => {
    const html = renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={two} />);
    expect(html).toMatch(/id="[^"]*-metric-2"/);
    expect(html).toContain('value="memory_percent" selected=""');
    expect(html).toMatch(/id="[^"]*-metric-3"/);
    expect(html).not.toMatch(/id="[^"]*-metric-4"/);
    submit();
    const { data } = state.update.mock.calls.at(-1)![0] as { data: Record<string, unknown> };
    expect(JSON.parse(data.metric_query_json as string)).toMatchObject({ metric: 'cpu_percent', metrics: ['memory_percent'], group: '4' });
  });

  it('saves a legacy panel without a metrics key, and drops them when the type is not a line', () => {
    renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={PANEL} />);
    submit();
    let { data } = state.update.mock.calls.at(-1)![0] as { data: Record<string, unknown> };
    expect(JSON.parse(data.metric_query_json as string)).not.toHaveProperty('metrics');
    renderToStaticMarkup(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={{ ...two, chart_type: 'bar' }} />);
    submit();
    ({ data } = state.update.mock.calls.at(-1)![0] as { data: Record<string, unknown> });
    const saved = JSON.parse(data.metric_query_json as string);
    expect(saved).toMatchObject({ metric: 'cpu_percent', group: '4' });
    expect(saved).not.toHaveProperty('metrics');
  });

  it('keeps metrics through panelQueryJson only when asked', () => {
    expect(JSON.parse(panelQueryJson(two.metric_query_json, 'cpu_percent', '*', {})).metrics).toEqual(['memory_percent']);
    expect(JSON.parse(panelQueryJson(two.metric_query_json, 'cpu_percent', '*', { metrics: [] }))).not.toHaveProperty('metrics');
  });
});
