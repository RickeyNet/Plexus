import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToString } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import { TimeRangeBar } from '@/components/TimeRangeBar';

import { TimeRangeProvider } from './timeRange';
import { useTimeRange } from './timeRange-context';

/** The bar as first drawn on `url`, as after a reload or a followed link. */
function draw(url: string): string {
  return renderToString(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[url]}>
        <TimeRangeProvider>
          <TimeRangeBar />
        </TimeRangeProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const pressed = (html: string) => /aria-pressed="true"[^>]*>([^<]+)</.exec(html)?.[1];

describe('time range from the URL', () => {
  it.each(['1h', '90d', '365d'])('shows %s', (range) => {
    expect(pressed(draw(`/?range=${range}`))).toBe(range);
  });

  it('shows custom dates with the two days filled in', () => {
    const html = draw('/?range=2026-01-01..2026-01-31');
    expect(pressed(html)).toBe('Custom');
    expect(html).toContain('value="2026-01-01"');
    expect(html).toContain('value="2026-01-31"');
  });

  it.each(['banana', '2026-02-30..2026-03-02', '2026-03-02..2026-03-01', '2999-01-01..2999-01-02'])(
    'falls back to the default for %s',
    (bad) => {
      expect(pressed(draw(`/?range=${bad}`))).toBe('6h');
    },
  );
});

function Held() {
  return <output>{useTimeRange().range}</output>;
}

describe("another page's ?range=", () => {
  it.each(['/monitoring/capacity?range=365d', '/monitoring/events?range=24h'])('leaves the range alone: %s', (url) => {
    const html = renderToString(
      <MemoryRouter initialEntries={[url]}>
        <TimeRangeProvider>
          <Held />
        </TimeRangeProvider>
      </MemoryRouter>,
    );
    expect(html).toBe('<output>6h</output>');
  });
});

describe('compare with previous', () => {
  const toggle = (html: string) => /aria-pressed="(true|false)"[^>]*>Compare with previous</.exec(html)?.[1];

  it.each(['/devices/1', '/devices/1/overview', '/devices/1/interfaces'])('is offered on %s', (path) => {
    expect(toggle(draw(path))).toBe('false');
    expect(toggle(draw(`${path}?compare=previous`))).toBe('true');
    expect(toggle(draw(`${path}?compare=off`))).toBe('false');
  });

  it.each(['/', '/devices/1/flow', '/devices/1/timeline', '/network-tools/traffic'])('is not offered on %s', (path) => {
    expect(toggle(draw(`${path}?compare=previous`))).toBeUndefined();
  });
});
