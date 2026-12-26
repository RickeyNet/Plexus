// @vitest-environment jsdom
// The second switch of a vPC pair, confirmed as a person would: the button in its
// row, the dialog, the reason, and what is sent.
import type { ReactNode } from 'react';
import { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { useCommitUpgradeDevices, useUpgradeCampaign } from '@/api/upgrades';

import { CampaignViewerModal } from './CampaignViewerModal';

vi.mock('@/api/upgrades', async (original) => ({
  ...(await original<typeof import('@/api/upgrades')>()),
  useUpgradeCampaign: vi.fn(),
  useCommitUpgradeDevices: vi.fn(),
}));
vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children, footer }: { isOpen: boolean; title?: string; children: ReactNode; footer?: ReactNode }) =>
    isOpen ? (
      <div role="dialog" aria-label={title}>
        {children}
        {footer}
      </div>
    ) : null,
}));

const device = {
  campaign_id: 3,
  target_image: 'nxos64-cs.10.6.2.F.bin',
  prestage_status: 'completed',
  transfer_status: 'completed',
  verify_status: 'pending',
};
const campaign = {
  id: 3,
  name: 'Lab vPC pair',
  status: 'activate_complete',
  image_map: {},
  options: {},
  can_manage: true,
  events: [],
  operations: [],
  devices: [
    { ...device, id: 1, ip_address: '192.0.2.11', hostname: 'lab-leaf-1', activate_status: 'completed', phase: 'pair_check_pending', pair_state: 'pending' },
    {
      ...device,
      id: 2,
      ip_address: '192.0.2.12',
      hostname: 'lab-leaf-2',
      activate_status: 'held',
      phase: 'awaiting_commit',
      pair_state: 'waiting',
      state_reasons: ['vPC peer: peer link is down'],
    },
  ],
};

let root: Root;
let host: HTMLElement;
const send = vi.fn();

async function show(canManage: boolean) {
  vi.mocked(useUpgradeCampaign).mockReturnValue({
    data: { ...campaign, can_manage: canManage },
    isPending: false,
    error: null,
  } as unknown as ReturnType<typeof useUpgradeCampaign>);
  vi.mocked(useCommitUpgradeDevices).mockReturnValue({ mutate: send, isPending: false } as unknown as ReturnType<
    typeof useCommitUpgradeDevices
  >);
  await act(async () =>
    root.render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <CampaignViewerModal campaignId={3} onClose={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>,
    ),
  );
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal('WebSocket', class { close() {} });
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const dialog = () => host.querySelector<HTMLElement>('[role=dialog][aria-label="Upgrade second peer"]');
const button = (within: HTMLElement) =>
  [...within.querySelectorAll('button')].find((b) => b.textContent === 'Upgrade second peer')!;
const click = (el: HTMLElement) => act(async () => el.click());

it('asks for a reason and then sends only the waiting switch', async () => {
  await show(true);
  await click(button(host));
  expect(dialog()!.textContent).toContain('lab-leaf-2: vPC peer: peer link is down');
  expect(dialog()!.textContent).toContain('reloads the switch');

  await click(button(dialog()!));
  expect(dialog()!.textContent).toContain('Give a reason of at least 10 characters');
  expect(send).not.toHaveBeenCalled();

  const field = dialog()!.querySelector('textarea')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(field, 'Hosts are dual homed');
    field.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await click(button(dialog()!));
  expect(send).toHaveBeenCalledTimes(1);
  expect(send.mock.calls[0][0]).toEqual({ campaignId: 3, deviceIds: [2], overrideReason: 'Hosts are dual homed' });

  await act(async () => send.mock.calls[0][1].onSuccess());
  expect(dialog()).toBeNull();
});

it('is off for someone who may only look', async () => {
  await show(false);
  expect(button(host).disabled).toBe(true);
});
