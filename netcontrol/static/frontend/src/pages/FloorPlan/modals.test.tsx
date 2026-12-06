import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { buttonAttrs, expectFormWiring } from '@/components/modalFormTesting';

import { AddFloorModal, EditFloorModal } from './modals';

const state = vi.hoisted(() => ({
  // What the last Modal was given as its body.
  modalChildren: null as unknown,
}));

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
  state.modalChildren = null;
});

describe('AddFloorModal', () => {
  it('submits through a form so Enter in a field adds the floor', () => {
    expectFormWiring(render(<AddFloorModal siteId={1} onClose={() => {}} />), 'Add Floor');
  });

  it('keeps the form off while the name is empty, like the button', () => {
    const html = render(<AddFloorModal siteId={1} onClose={() => {}} />);
    expect(buttonAttrs(html, 'Add Floor')).toContain('disabled=""');
    const form = state.modalChildren as ReactElement<{ disabled?: boolean }>;
    expect(form.props.disabled).toBe(true);
  });
});

describe('EditFloorModal', () => {
  it('submits through a form so Enter in a field saves', () => {
    const floor = { id: 3, name: 'Level 2', floor_number: 2 } as Parameters<typeof EditFloorModal>[0]['floor'];
    const html = render(<EditFloorModal floor={floor} onClose={() => {}} />);
    expectFormWiring(html, 'Save');
    const form = state.modalChildren as ReactElement<{ disabled?: boolean }>;
    expect(form.props.disabled).toBe(false);
  });
});
