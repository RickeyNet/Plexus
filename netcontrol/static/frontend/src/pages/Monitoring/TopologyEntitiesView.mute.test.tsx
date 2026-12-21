// @vitest-environment jsdom
// The Integrations table with the real mute dialog and the real selection
// hook: after a bulk mute that fails partway, the rows already muted are
// unticked and the dialog's retry sends only the rest.
import type { ReactNode } from 'react';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { TopologyMuteBulkCreate } from '@/api/monitoring';
import { BULK_MUTE_MAX } from '@/pages/Dashboard/sourceHealth';

import { tunnelEntity } from './topologyEntitiesTesting';
import { TopologyEntitiesView } from './TopologyEntitiesView';

const state = vi.hoisted(() => ({ bulkMute: vi.fn() }));

vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: { role: 'admin' } }),
}));
vi.mock('@/api/compliance', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/compliance')>()),
  useInventoryGroups: () => ({ data: undefined }),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ alert: vi.fn(), confirm: vi.fn() }),
}));
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));
vi.mock('@/api/monitoring', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/api/monitoring')>();
  const idle = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false };
  return {
    ...real,
    useUnmuteTopologyEntity: () => idle,
    useBulkUnmuteTopologyEntities: () => idle,
    useMuteTopologyEntity: () => idle,
    useBulkMuteTopologyEntities: () => ({ ...idle, mutateAsync: state.bulkMute }),
  };
});

let root: Root;
let host: HTMLElement;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  state.bulkMute.mockReset();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

const button = (scope: string, label: string) =>
  [...host.querySelectorAll<HTMLButtonElement>(`${scope} button`)].find((b) => b.textContent?.trim().startsWith(label))!;

describe('TopologyEntitiesView bulk mute that fails partway', () => {
  it('unticks the rows already muted and the retry sends only the others', async () => {
    const rows = Array.from({ length: 2 * BULK_MUTE_MAX + 1 }, (_, i) => tunnelEntity(i + 1));
    const id = (n: number) => `vpn:peer>${n}`;
    state.bulkMute
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(new Error('Server busy.'))
      .mockResolvedValue({});

    await act(async () =>
      root.render(
        <MemoryRouter initialEntries={['/monitoring/availability/integrations?provider=meraki']}>
          <TopologyEntitiesView entities={rows} />
        </MemoryRouter>,
      ),
    );
    await act(async () => host.querySelector<HTMLInputElement>('input[aria-label="Select every row listed"]')!.click());
    expect(button('[aria-label="Selected rows"]', 'Mute selected').textContent).toContain('1,001');
    await act(async () => button('[aria-label="Selected rows"]', 'Mute selected').click());

    const input = host.querySelector<HTMLInputElement>('input[id$="-reason"]')!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'Peer gone');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await act(async () => button('.modal-footer', 'Mute').click());

    // First request stored 500, the second failed: the dialog says so and skips them.
    expect(state.bulkMute).toHaveBeenCalledTimes(2);
    expect(host.textContent).toContain('Server busy.');
    expect(host.textContent).toContain('500 of 1,001 are already muted');
    // The table unticked exactly those 500 rows and kept the other 501.
    const ticked = (n: number) =>
      host.querySelector<HTMLInputElement>(`input[aria-label="Select Branch-${n} - Partner VPN"]`)!.checked;
    expect(ticked(1)).toBe(false);
    expect(ticked(500)).toBe(false);
    expect(ticked(501)).toBe(true);
    expect(ticked(1001)).toBe(true);
    expect(button('[aria-label="Selected rows"]', 'Mute selected').textContent).toContain('501');

    await act(async () => button('.modal-footer', 'Mute').click());
    // 501 rows left: sent as 500, then 1.
    expect(state.bulkMute).toHaveBeenCalledTimes(4);
    const retry = [2, 3].flatMap((i) => (state.bulkMute.mock.calls[i][0] as TopologyMuteBulkCreate).entities);
    expect(retry).toHaveLength(501);
    expect(retry[0].entity_id).toBe(id(501));
    expect(retry[500].entity_id).toBe(id(1001));
    // Stored: the dialog closed and the selection cleared.
    expect(host.querySelector('[role="dialog"]')).toBeNull();
    expect(ticked(501)).toBe(false);
  });
});
