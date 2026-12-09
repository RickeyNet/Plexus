import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { IpamSnapshotConfig } from '@/api/ipam';

import { SnapshotScheduleBar } from './SnapshotScheduleBar';
import { snapshotConfigProblem } from './snapshotSchedule';

const CONFIG: IpamSnapshotConfig = {
  enabled: true,
  interval_hours: 24,
  alerts_enabled: true,
  warning_pct: 80,
  critical_pct: 90,
  forecast_days: 30,
};

const state = vi.hoisted(() => ({
  role: 'admin',
  answer: { isError: false, data: undefined } as Record<string, unknown>,
}));

vi.mock('@/api/auth', () => ({ useIsAdmin: () => state.role === 'admin' }));
vi.mock('@/api/ipam', () => ({
  useIpamSnapshotConfig: () => state.answer,
  useUpdateIpamSnapshotConfig: () => ({ isPending: false, mutate: vi.fn() }),
}));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ alert: vi.fn() }) }));

describe('snapshot schedule', () => {
  beforeEach(() => {
    state.role = 'admin';
    state.answer = { isError: false, isFetching: false, refetch: vi.fn(), data: { config: CONFIG } };
  });

  it('shows the schedule and thresholds an admin can save', () => {
    const html = renderToStaticMarkup(<SnapshotScheduleBar />);
    expect(html).toContain('Scheduled utilization snapshots');
    expect(html).toContain('Subnet fill alerts');
    expect(html).toContain('aria-label="Snapshot interval in hours"');
    expect(html).toContain('value="24"');
    expect(html).toContain('value="80"');
    expect(html).toContain('value="90"');
    expect(html).toContain('value="30"');
    expect(html).toContain('>Save<');
    expect(html).not.toContain('disabled=""><');
  });

  it('shows everyone else the values without a way to change them', () => {
    state.role = 'user';
    const html = renderToStaticMarkup(<SnapshotScheduleBar />);
    expect(html).toContain('Only admins can change this.');
    expect(html).not.toContain('>Save<');
    expect(html.match(/disabled=""/g)).toHaveLength(6);
  });

  it('says when the setting could not be read', () => {
    state.answer = { isError: true, isFetching: false, refetch: vi.fn(), data: undefined, error: new Error('boom') };
    expect(renderToStaticMarkup(<SnapshotScheduleBar />)).toContain('Failed to load snapshot schedule');
  });

  it('checks the values as the server does', () => {
    expect(snapshotConfigProblem(CONFIG)).toBeNull();
    expect(snapshotConfigProblem({ ...CONFIG, interval_hours: 0 })).toBe(
      'The interval must be a whole number from 1 to 168.',
    );
    expect(snapshotConfigProblem({ ...CONFIG, forecast_days: Number.NaN })).toContain('forecast window');
    expect(snapshotConfigProblem({ ...CONFIG, warning_pct: 90 })).toBe(
      'The warning threshold must be below the critical threshold.',
    );
  });
});
