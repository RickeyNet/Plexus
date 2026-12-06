import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { buttonAttrs, expectFormWiring } from '@/components/modalFormTesting';

import type { Tag } from '@/api/customData';

import { TagModal } from './TagModal';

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

const TAG: Tag = { id: 3, name: 'core', color: 'blue', description: '' };

describe('TagModal', () => {
  it('submits through a form so Enter in a field saves', () => {
    const html = render(<TagModal tag={null} onClose={() => {}} />);
    expectFormWiring(html, 'Create tag');
  });

  it('ties the save of an existing tag to the form', () => {
    const html = render(<TagModal tag={TAG} onClose={() => {}} />);
    const formId = /<form id="([^"]+)"/.exec(html)?.[1];
    expect(buttonAttrs(html, 'Save tag')).toContain(`form="${formId}"`);
    // Enter goes through the form, which is on while no save is in flight.
    const form = state.modalChildren as ReactElement<{ disabled?: boolean }>;
    expect(form.props.disabled).toBe(false);
  });
});
