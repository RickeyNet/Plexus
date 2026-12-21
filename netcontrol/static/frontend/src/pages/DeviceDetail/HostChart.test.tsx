import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({
  args: [] as unknown[][],
  events: [] as Record<string, unknown>[],
  changes: [] as Record<string, unknown>[],
  deployments: [] as Record<string, unknown>[],
  changeArgs: [] as unknown[][],
  deploymentArgs: [] as unknown[][],
  annotations: [] as unknown[][],
  names: [] as (string | undefined)[],
}));

vi.mock('./useDeviceName', () => ({ useDeviceName: () => 'edge-sw1' }));

vi.mock('@/api/dashboard', () => ({
  useHostAlertMarks: (...args: unknown[]) => {
    state.args.push(args);
    return { data: state.events };
  },
  useHostConfigChangeMarks: (...args: unknown[]) => {
    state.changeArgs.push(args);
    return { data: state.changes };
  },
  useHostDeploymentMarks: (...args: unknown[]) => {
    state.deploymentArgs.push(args);
    return { data: state.deployments };
  },
}));
vi.mock('@/lib/timeRange-context', () => ({ useTimeRange: () => ({ range: '7d' }) }));
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: (props: { annotations?: unknown[]; downloadName?: string }) => {
    state.names.push(props.downloadName);
    state.annotations.push(props.annotations ?? []);
    return null;
  },
}));

import { HostChart } from './HostChart';

const SERIES = [
  {
    name: 'CPU',
    data: [
      { time: '2026-01-02 08:00:00', value: 1 },
      { time: '2026-01-02 12:00:00', value: 2 },
    ],
  },
];
const alert = (over: Record<string, unknown>) => ({
  id: 1,
  metric: 'cpu',
  severity: 'critical',
  message: 'cpu high',
  created_at: '2026-01-02 10:00:00',
  cleared_at: null,
  ...over,
});

describe('HostChart', () => {
  beforeEach(() => {
    state.args = [];
    state.annotations = [];
    state.names = [];
    state.events = [];
    state.changes = [];
    state.deployments = [];
    state.changeArgs = [];
    state.deploymentArgs = [];
  });

  it('adds the device to the name of the saved chart', () => {
    renderToStaticMarkup(<HostChart hostId={7} series={SERIES} downloadName="CPU %" />);
    expect(state.names).toEqual(['CPU % edge-sw1']);
  });

  it('asks for the alerts of this device over the page range', () => {
    renderToStaticMarkup(<HostChart hostId={7} series={SERIES} />);
    expect(state.args[0]).toEqual([7, '7d']);
  });

  it('marks the raise and clear inside the plotted span, not those outside it', () => {
    state.events = [
      alert({ cleared_at: '2026-01-02 11:00:00' }),
      alert({ id: 2, created_at: '2026-01-01 10:00:00', cleared_at: '2026-01-02 09:00:00' }),
    ];
    renderToStaticMarkup(<HostChart hostId={7} series={SERIES} />);
    expect(state.annotations[0].map((m) => (m as { title: string }).title)).toEqual([
      'Raised cpu (critical)',
      'Cleared cpu (critical)',
      'Cleared cpu (critical)',
    ]);
  });

  it('marks config changes and deployments of this device at their times, inside the span only', () => {
    state.changes = [
      { id: 1, status: 'open', diff_lines_added: 3, diff_lines_removed: 1, detected_at: '2026-01-02 09:00:00' },
      { id: 2, status: 'open', diff_lines_added: 1, diff_lines_removed: 0, detected_at: '2026-01-01 09:00:00' },
    ];
    state.deployments = [
      { id: 5, name: 'Upgrade', status: 'completed', started_at: '2026-01-02 11:00:00', finished_at: null },
      { id: 6, name: 'Late', status: 'completed', started_at: '2026-01-03 11:00:00', finished_at: null },
    ];
    renderToStaticMarkup(<HostChart hostId={7} series={SERIES} />);
    expect(state.changeArgs[0]).toEqual([7, '7d']);
    expect(state.deploymentArgs[0]).toEqual([7, '7d']);
    expect(state.annotations[0]).toEqual([
      { timestamp: '2026-01-02 09:00:00', category: 'config', title: 'Config change (+3 -1)' },
      { timestamp: '2026-01-02 11:00:00', category: 'deployment', title: 'Deployment: Upgrade (completed)' },
    ]);
  });

  it('asks for nothing without a device', () => {
    renderToStaticMarkup(<HostChart hostId={null} series={SERIES} />);
    expect(state.args[0]).toEqual([null, '7d']);
    expect(state.annotations[0]).toEqual([]);
  });
});
