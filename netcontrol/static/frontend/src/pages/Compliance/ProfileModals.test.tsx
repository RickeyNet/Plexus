import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { buttonAttrs, expectFormWiring } from '@/components/modalFormTesting';

import { NewProfileModal } from './ProfileModals';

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

describe('NewProfileModal', () => {
  it('submits through a form so Enter in a field saves', () => {
    const html = render(<NewProfileModal onClose={() => {}} />);
    expectFormWiring(html, 'Create');
  });

  it('does not create a profile without a name', () => {
    const onClose = vi.fn();
    const html = render(<NewProfileModal onClose={onClose} />);
    expect(buttonAttrs(html, 'Create')).toContain('disabled=""');
    // Enter in a field goes through the form, which is off like the button.
    const form = state.modalChildren as ReactElement<{ disabled?: boolean }>;
    expect(form.props.disabled).toBe(true);
    expect(state.apiRequest).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});
