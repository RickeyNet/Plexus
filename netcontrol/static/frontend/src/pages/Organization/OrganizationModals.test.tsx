import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, it, vi } from 'vitest';

import { expectFormWiring } from '@/components/modalFormTesting';

import { TenantModal, TreeNodeModal } from './OrganizationModals';

// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer }: { children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

function render(node: ReactNode): string {
  return renderToStaticMarkup(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
}

describe('organization dialogs', () => {
  it('TenantModal submits through a form so Enter in a field saves', () => {
    expectFormWiring(render(<TenantModal tenant={null} onClose={() => {}} />), 'Add tenant');
  });

  it('TreeNodeModal submits through a form so Enter in a field saves', () => {
    expectFormWiring(render(<TreeNodeModal kind="region" node={null} onClose={() => {}} />), 'Add region');
  });
});
