import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { ReconcileCard } from './ReconcileCard';

vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: vi.fn(), alert: vi.fn() }),
}));

const run = (id: number, triggered_by: string) => ({ id, source_id: 4, status: 'completed', triggered_by });

describe('ReconcileCard', () => {
  it('marks only the runs started by the schedule', () => {
    const html = renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <ReconcileCard
          runs={[run(1, 'schedule'), run(2, 'admin-example'), run(3, '')]}
          diffs={[]}
          sources={[]}
          runsError={null}
          diffsError={null}
        />
      </QueryClientProvider>,
    );
    expect(html.match(/>Scheduled</g)).toHaveLength(1);
    expect(html.indexOf('>Scheduled<')).toBeLessThan(html.indexOf('</tr>', html.indexOf('<tbody>')));
  });
});
