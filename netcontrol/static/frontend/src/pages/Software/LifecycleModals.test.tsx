import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, it, vi } from 'vitest';

import { expectFormWiring } from '@/components/modalFormTesting';

import { ContractModal, LifecycleSettingsModal } from './LifecycleModals';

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

describe('lifecycle dialogs', () => {
  it('LifecycleSettingsModal submits through a form so Enter in a field saves', () => {
    const settings = {
      alerts_enabled: true,
      contract_warn_days: 60,
      support_warn_days: 90,
      last_check_at: '',
      last_check_alerts: 0,
    };
    expectFormWiring(render(<LifecycleSettingsModal settings={settings} onClose={() => {}} />), 'Save settings');
  });

  it('ContractModal submits through a form so Enter in a field saves', () => {
    expectFormWiring(render(<ContractModal contract={null} onClose={() => {}} />), 'Add contract');
  });
});
