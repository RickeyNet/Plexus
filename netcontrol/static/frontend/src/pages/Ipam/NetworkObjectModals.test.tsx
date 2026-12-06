import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { expectFormWiring } from '@/components/modalFormTesting';

import type { Vlan } from '@/api/networkObjects';

import { VlanModal, VrfModal } from './NetworkObjectModals';

const state = vi.hoisted(() => ({
  apiRequest: vi.fn(),
  // What the last Modal was given as its body.
  modalChildren: null as unknown,
}));

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiRequest: state.apiRequest };
});
// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer }: { children: ReactNode; footer?: ReactNode }) => {
    state.modalChildren = children;
    return (
      <div role="dialog">
        {children}
        <div className="modal-footer">{footer}</div>
      </div>
    );
  },
}));

const VLAN: Vlan = {
  id: 12,
  vid: 120,
  name: 'users',
  site_id: null,
  site: null,
  description: '',
  origin: 'manual',
  created_at: '2026-11-01 00:00:00',
  device_count: 0,
  interface_count: 0,
  prefix_count: 0,
  name_mismatch: false,
};

function render(node: ReactNode): string {
  return renderToStaticMarkup(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  state.apiRequest.mockReset();
  state.apiRequest.mockResolvedValue(VLAN);
  state.modalChildren = null;
});

describe('VrfModal', () => {
  it('adds through a form so Enter in a field saves', () => {
    expectFormWiring(render(<VrfModal vrf={null} onClose={() => {}} />), 'Add VRF');
  });
});

describe('VlanModal', () => {
  it('saves through a form so Enter in a field saves', () => {
    expectFormWiring(render(<VlanModal vlan={VLAN} onClose={() => {}} />), 'Save VLAN');
  });

  it('saves the VLAN when the form is submitted', async () => {
    const onClose = vi.fn();
    render(<VlanModal vlan={VLAN} onClose={onClose} />);
    const form = state.modalChildren as ReactElement<{ onSubmit: () => void; disabled?: boolean }>;
    expect(form.props.disabled).toBe(false);
    form.props.onSubmit();
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(state.apiRequest).toHaveBeenCalledWith('/ipam/vlans/12', expect.objectContaining({ method: 'PUT' }));
  });
});
