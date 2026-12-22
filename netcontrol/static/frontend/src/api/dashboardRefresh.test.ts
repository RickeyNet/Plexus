// The summary hook the status panel reads carries the Dashboard's refresh
// interval, so a status panel refreshes on it.
import { beforeEach, describe, expect, it, vi } from 'vitest';

const queryArgs = vi.hoisted(() => [] as Record<string, unknown>[]);
vi.mock('@tanstack/react-query', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@tanstack/react-query')>()),
  useQuery: (options: Record<string, unknown>) => {
    queryArgs.push(options);
    return {};
  },
}));

import { DASHBOARD_REFRESH_MS, useDashboard } from './dashboard';

describe('useDashboard', () => {
  beforeEach(() => {
    queryArgs.length = 0;
  });

  it('refreshes on the Dashboard interval and is on unless turned off', () => {
    useDashboard();
    expect(queryArgs.at(-1)).toMatchObject({ queryKey: ['dashboard'], refetchInterval: DASHBOARD_REFRESH_MS, enabled: true });
    useDashboard(false);
    expect(queryArgs.at(-1)).toMatchObject({ refetchInterval: DASHBOARD_REFRESH_MS, enabled: false });
  });
});
