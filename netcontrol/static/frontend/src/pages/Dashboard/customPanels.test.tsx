// Custom dashboard panels, rendered without a DOM with invented data: a
// `$host` panel asks for the variable's default before a host is picked, an
// edit keeps the panel's group and place, and a panel refreshes on the
// Dashboard's interval.
import { isValidElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { DASHBOARD_REFRESH_MS, type DashboardPanel } from '@/api/dashboard';

import { dashboardVariableValues, panelQueryJson, resolvePanelValue } from './helpers';
import { Panel } from './Panel';
import { PanelModal } from './PanelModal';

const state = vi.hoisted(() => ({
  metricArgs: [] as Record<string, unknown>[],
  annotationArgs: [] as Record<string, unknown>[],
  update: vi.fn(),
  create: vi.fn(),
  form: null as unknown,
}));

vi.mock('@/api/dashboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/dashboard')>()),
  useMetricsQuery: (args: Record<string, unknown>) => {
    state.metricArgs.push(args);
    return { data: { data: [] }, isPending: false, error: null };
  },
  useAnnotations: (args: Record<string, unknown>) => {
    state.annotationArgs.push(args);
    return { data: [], isPending: false, error: null };
  },
  useCreatePanel: () => ({ isPending: false, mutate: state.create }),
  useUpdatePanel: () => ({ isPending: false, mutate: state.update }),
}));
vi.mock('@/pages/Monitoring/useCustomMetricOptions', () => ({ useCustomMetricOptions: () => [] }));
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: () => null,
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
  state.annotationArgs = [];
  state.update.mockReset();
  state.create.mockReset();
  state.form = null;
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
