import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { type RunbookBody, useSaveRunbook } from './diagnosis';

const BODY: RunbookBody = {
  name: 'Neighbor gone',
  description: '',
  device_types: ['cisco_ios'],
  findings: { inconclusive: 'Nothing found.' },
  default_finding: 'inconclusive',
  on_alerts: [],
  steps: [],
};

function saveHook() {
  let save!: ReturnType<typeof useSaveRunbook>;
  function Probe() {
    save = useSaveRunbook();
    return null;
  }
  renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <Probe />
    </QueryClientProvider>,
  );
  return save;
}

afterEach(() => vi.unstubAllGlobals());

describe('useSaveRunbook', () => {
  // Without the version the server saves over someone else's newer one.
  it('sends the version that was edited with a save', async () => {
    const fetchMock = vi.fn(
      async (_url: string, _init?: RequestInit) =>
        new Response('{}', { headers: { 'content-type': 'application/json' } }),
    );
    vi.stubGlobal('fetch', fetchMock);

    await saveHook().mutateAsync({ id: 7, version: 3, body: BODY });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/diagnosis/runbooks/7');
    expect(init?.method).toBe('PUT');
    expect(JSON.parse(init?.body as string)).toEqual({ ...BODY, version: 3 });
  });
});
