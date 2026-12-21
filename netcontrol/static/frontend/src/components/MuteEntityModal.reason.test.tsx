// @vitest-environment jsdom
// The reason typed into the dialog like a person would: past 500 targets the
// Mute button must still enable (static markup cannot change a field).
import type { ReactNode } from 'react';
import { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { TopologyMuteTarget } from '@/api/monitoring';
import { BULK_MUTE_MAX } from '@/pages/Dashboard/sourceHealth';

import { MuteEntityModal } from './MuteEntityModal';

vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

let root: Root;
let host: HTMLElement;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

const muteButton = () =>
  [...host.querySelectorAll<HTMLButtonElement>('.modal-footer button')].find((b) => b.textContent?.trim() === 'Mute')!;

async function typeReason(value: string) {
  const input = host.querySelector<HTMLInputElement>('input[id$="-reason"]')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

describe('MuteEntityModal with more than one request of targets', () => {
  it('keeps Mute disabled without a reason and enables it once one is typed', async () => {
    const many: TopologyMuteTarget[] = Array.from({ length: BULK_MUTE_MAX + 1 }, (_, i) => ({
      provider: 'meraki',
      org_ref: 7,
      entity_type: 'tunnel',
      entity_id: `vpn:peer>${i}`,
      name: `Branch-${i} - Partner VPN`,
      site: `Branch-${i}`,
    }));
    await act(async () =>
      root.render(
        <QueryClientProvider client={new QueryClient()}>
          <MuteEntityModal targets={many} onClose={() => {}} />
        </QueryClientProvider>,
      ),
    );
    expect(host.textContent).toContain('501 are muted in 2 requests of up to 500');
    expect(muteButton().disabled).toBe(true);
    await typeReason('Peer gone');
    expect(muteButton().disabled).toBe(false);
  });
});
