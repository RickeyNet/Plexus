import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { DownSummarySection } from './DownSummarySection';

vi.mock('@/api/settings', () => ({ useSetDownSummaryLimit: () => ({ mutate: vi.fn(), isPending: false }) }));

const render = (limit: number | undefined) =>
  renderToStaticMarkup(
    <MemoryRouter>
      <DownSummarySection limit={limit} />
    </MemoryRouter>,
  );

describe('DownSummarySection', () => {
  it('shows the stored limit and links its guide', () => {
    const html = render(25);
    expect(html).toContain('Summarize from this many new down alerts');
    expect(html).toContain('value="25"');
    expect(html).toContain('href="/help/Alert-Notification-Channels#down-summary"');
  });

  it('shows nothing until the setting is read', () => {
    expect(render(undefined)).toBe('');
  });
});
