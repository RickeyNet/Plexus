// @vitest-environment jsdom
// Reopen a saved Cato source and send the existing Socket through the real import form.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { expect, it, vi } from 'vitest';

import * as client from '@/api/client';

import { SourcesModal } from './SourcesModal';

vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({}) }));

it('imports an older Socket in place from Map Sources without assigning a group profile', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const qc = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  const source = { key: 'org:4', id: 4, type: 'cato', name: 'Branches', snapshot_id: 9, enabled: true };
  qc.setQueryData(['auth', 'status'], { role: 'admin' });
  qc.setQueryData(['meraki', 'sources'], { sources: [source] });
  qc.setQueryData(['snmp-profiles'], [{ id: 'only', name: 'Only profile', enabled: true }]);
  qc.setQueryData(['meraki', 'importable-devices', source.id], {
    suggested_group_name: source.name,
    monitoring_enabled: true,
    devices: [{
      key: 'd:old', name: 'Old Socket', ip: '192.0.2.21', device_type: 'cato_socket',
      capabilities: { snmp_polling: true, config_backup: false },
      existing: { host_id: 7, hostname: 'Branch', group_id: 3, group_name: 'Branches', effective_monitoring_mode: 'source' },
    }],
  });
  // Leave unrelated reads pending; respond only to the import.
  const request = vi.spyOn(client, 'apiRequest').mockImplementation(async (_, options) => {
    if (options?.method !== 'POST') return new Promise<never>(() => {});
    return {
      counts: { added: 0, skipped: 1, errors: 0 }, errors: [], monitoring_enabled: true,
      snmp_profile: { status: 'none' }, backup_policy: { status: 'none' },
      updated: [{ hostname: 'Branch', previous_monitoring_mode: 'source', monitoring_mode: 'full' }],
    };
  });
  const root = createRoot(document.createElement('div'));
  const button = (label: string) => [...document.querySelectorAll('button')].find((b) => b.textContent === label)!;
  try {
    await act(async () => root.render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <SourcesModal isOpen onClose={vi.fn()} onDiscoverNeighbors={vi.fn()} />
        </MemoryRouter>
      </QueryClientProvider>,
    ));
    await act(async () => button('Import devices').click());
    const box = document.querySelector<HTMLInputElement>('input[aria-label="Import Old Socket"]')!;
    expect(box.disabled).toBe(false);
    expect(box.checked).toBe(false);
    await act(async () => box.click());
    expect(box.checked).toBe(true);
    await act(async () => button('Import 1 device').click());
    expect(request).toHaveBeenCalledWith('/sources/4/import-devices', {
      method: 'POST', body: { device_keys: ['d:old'], group_id: 3 },
    });
    expect(document.body.textContent).toContain('(Branch) switched to Full monitoring');
    expect(document.body.textContent).not.toContain('left as they are');
  } finally {
    await act(async () => root.unmount());
    qc.clear();
    request.mockRestore();
    vi.unstubAllGlobals();
  }
});
