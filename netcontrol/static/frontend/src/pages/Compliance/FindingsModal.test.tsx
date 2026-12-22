import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { FindingsModal } from './FindingsModal';

// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children }: { children: ReactNode }) => <div role="dialog">{children}</div>,
}));

function render(findings: object[]): string {
  const client = new QueryClient();
  client.setQueryData(['compliance-result', 1], {
    id: 1,
    hostname: 'sw1',
    status: 'non-compliant',
    findings: JSON.stringify(findings),
  });
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <FindingsModal resultId={1} onClose={() => {}} onRescan={() => {}} />
    </QueryClientProvider>,
  );
}

describe('FindingsModal', () => {
  it('names the rule in the label of each Fix options button', () => {
    const html = render([
      { name: 'VTY requires SSH', passed: false, remediation: ['line vty 0 4'] },
      { name: 'HTTP server disabled', passed: false, remediation: ['no ip http server'] },
      { name: 'NTP server configured', passed: true, remediation: ['ntp server 192.0.2.50'] },
      { name: 'Storm control configured', passed: false, remediation: null },
    ]);
    const buttons = html.match(/<button[^>]*>Fix options[^<]*<\/button>/g) ?? [];
    const labels = buttons.map((button) => /aria-label="([^"]*)"/.exec(button)?.[1]);
    expect(labels).toEqual(['Fix options for VTY requires SSH', 'Fix options for HTTP server disabled']);
  });
});
