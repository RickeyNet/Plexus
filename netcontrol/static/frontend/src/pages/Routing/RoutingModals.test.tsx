import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { expectFormWiring } from '@/components/modalFormTesting';

import { AutonomousSystemModal, PeeringModal } from './RoutingModals';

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

function render(node: ReactNode): string {
  return renderToStaticMarkup(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  state.apiRequest.mockReset();
  state.apiRequest.mockResolvedValue({});
  state.modalChildren = null;
});

describe('AutonomousSystemModal', () => {
  it('adds through a form so Enter in a field saves', () => {
    expectFormWiring(render(<AutonomousSystemModal record={null} onClose={() => {}} />), 'Add AS');
  });

  it('does not save an AS without a valid number', () => {
    const onClose = vi.fn();
    render(<AutonomousSystemModal record={null} onClose={onClose} />);
    const form = state.modalChildren as ReactElement<{ onSubmit: () => void }>;
    form.props.onSubmit();
    expect(state.apiRequest).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('PeeringModal', () => {
  it('adds through a form so Enter in a field saves', () => {
    expectFormWiring(render(<PeeringModal record={null} onClose={() => {}} />), 'Add peering');
  });
});
