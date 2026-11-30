import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { McpTokenRecord } from '@/api/settings';

import { McpTokenExpiryModal } from './McpTokenExpiryModal';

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

const TOKEN: McpTokenRecord = {
  id: 7,
  name: 'report-bot',
  token_prefix: 'plx_mcp_abcd',
  owner_user_id: 1,
  owner_username: 'admin',
  owner_role: 'admin',
  categories: ['inventory'],
  expires_at: '2026-08-01',
  created_at: '2026-01-01 00:00:00',
  created_by: 'admin',
  last_used_at: '',
  call_count: 0,
  revoked_at: '',
};

function renderModal(token: McpTokenRecord): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <McpTokenExpiryModal token={token} expiryDefaultDays={90} expiryMaxDays={365} onClose={() => {}} />
    </QueryClientProvider>,
  );
}

describe('McpTokenExpiryModal', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-06-15T12:00:00Z'));
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("starts at the token's expiry date, limited to today and the maximum", () => {
    const html = renderModal(TOKEN);
    expect(html).toContain('Change expiry');
    expect(html).toMatch(/<label[^>]*>Expiry date<\/label>/);
    expect(html).toContain('value="2026-08-01"');
    expect(html).toContain('min="2026-06-15"');
    expect(html).toContain('max="2027-06-15"');
    expect(html).toContain('Save expiry');
  });

  it('starts at the default for a token without an expiry date', () => {
    const html = renderModal({ ...TOKEN, expires_at: '' });
    expect(html).toContain('value="2026-09-13"');
    expect(html).toContain('without an expiry date');
  });
});
