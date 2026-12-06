import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { McpTokenModal } from './McpTokenModal';

// The real Modal portals into document.body, which the node test environment
// has none of; render its title, body and footer in place instead.
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

function renderModal(): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <McpTokenModal categories={['inventory']} expiryDefaultDays={90} expiryMaxDays={365} onClose={() => {}} />
    </QueryClientProvider>,
  );
}

describe('McpTokenModal', () => {
  it('submits through a form, so Enter in a field creates the token', () => {
    const html = renderModal();
    const formId = html.match(/<form id="([^"]+)"/)?.[1];
    expect(formId).toBeTruthy();
    const submit = html.match(/<button[^>]*type="submit"[^>]*>/)?.[0] ?? '';
    expect(submit).toContain(`form="${formId}"`);
  });

  it('has no button inside the form that would submit it by accident', () => {
    const html = renderModal();
    const body = html.slice(html.indexOf('<form'), html.indexOf('</form>'));
    for (const button of body.match(/<button[^>]*>/g) ?? []) {
      expect(button).toContain('type="button"');
    }
  });
});
