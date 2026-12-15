import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { NotificationChannel } from '@/api/settings';
import { DialogProvider } from '@/components/DialogProvider';

import { NotificationRoutesSection } from './NotificationRoutesSection';

function render(channels: NotificationChannel[]): string {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, enabled: false } } });
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <DialogProvider>
          <NotificationRoutesSection channels={channels} routes={[]} />
        </DialogProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const CHANNEL = { id: 'c1', name: 'Ops webhook', type: 'webhook', enabled: true } as NotificationChannel;

describe('NotificationRoutesSection', () => {
  it('says a channel comes first while Add Routing Rule is disabled', () => {
    const html = render([]);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Add Routing Rule<\/button>/);
    expect(html).toContain('add a channel above first');
  });

  it('drops the hint once a channel exists', () => {
    const html = render([CHANNEL]);
    expect(html).not.toMatch(/disabled=""[^>]*>Add Routing Rule/);
    expect(html).not.toContain('add a channel above first');
    expect(html).toContain('No routing rules.');
  });
});
