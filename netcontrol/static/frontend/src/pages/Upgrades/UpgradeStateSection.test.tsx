import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { useUpgradeDeviceState, type UpgradeDeviceState } from '@/api/upgrades';

import { UpgradeStateSection } from './UpgradeStateSection';

vi.mock('@/api/upgrades', () => ({ useUpgradeDeviceState: vi.fn() }));

const capture = { created_at: '2026-01-01 10:00:00', status: 'success' };

function show(hostId: number | null, beforeId: number | null, afterId: number | null) {
  const data = {
    before: capture,
    after: capture,
    hosts: [{ host_id: hostId, hostname: 'sw-01', before_error: '', after_error: '', areas: [] }],
    verdict: 'passed',
    reasons: [],
    commit_deadline: null,
    override: null,
    before_backup_id: beforeId,
    after_backup_id: afterId,
  } as unknown as UpgradeDeviceState;
  vi.mocked(useUpgradeDeviceState).mockReturnValue({ data, isError: false } as ReturnType<
    typeof useUpgradeDeviceState
  >);
  return renderToStaticMarkup(
    <MemoryRouter>
      <UpgradeStateSection campaignId={1} deviceId={2} />
    </MemoryRouter>,
  );
}

afterEach(() => vi.clearAllMocks());

describe('UpgradeStateSection config backups', () => {
  it('links both records in Config Backups', () => {
    const html = show(5, 11, 12);
    expect(html).toContain('<a href="/api/config-backups/11/download">before</a>');
    expect(html).toContain('<a href="/api/config-backups/12/download">after</a>');
  });

  it('says why a device outside the inventory has none', () => {
    const html = show(null, null, null);
    expect(html).toContain('No config backup: this device is not in the inventory');
    expect(html).not.toContain('config-backups');
  });
});
