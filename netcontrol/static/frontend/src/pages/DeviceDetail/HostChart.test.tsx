import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({
  args: [] as unknown[][],
  events: [] as Record<string, unknown>[],
  annotations: [] as unknown[][],
}));

vi.mock('@/api/dashboard', () => ({
  useHostAlertMarks: (...args: unknown[]) => {
    state.args.push(args);
    return { data: state.events };
  },
}));
vi.mock('@/lib/timeRange-context', () => ({ useTimeRange: () => ({ range: '7d' }) }));
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: (props: { annotations?: unknown[] }) => {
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
    state.events = [];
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

  it('asks for nothing without a device', () => {
    renderToStaticMarkup(<HostChart hostId={null} series={SERIES} />);
    expect(state.args[0]).toEqual([null, '7d']);
    expect(state.annotations[0]).toEqual([]);
  });
});
