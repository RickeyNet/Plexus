import { prerender } from 'react-dom/static';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { ServicesTab } from './ServicesTab';

vi.mock('./ServiceListTab', () => ({ ServiceListTab: () => 'service-list-body' }));
vi.mock('./ProbesTab', () => ({ ProbesTab: () => 'probes-body' }));
vi.mock('./PathTestsTab', () => ({ PathTestsTab: () => 'path-tests-body' }));

// prerender waits for every Suspense boundary, so the lazy sub-tabs are in the HTML.
async function renderAt(path: string): Promise<string> {
  const { prelude } = await prerender(
    <MemoryRouter initialEntries={[path]}>
      <ServicesTab />
    </MemoryRouter>,
  );
  return new Response(prelude).text();
}

describe('ServicesTab', () => {
  it('opens Services by default and each sub-tab from its path', async () => {
    const first = await renderAt('/monitoring/services');
    expect(first).toContain('service-list-body');
    expect(first).toContain('>Probes<');
    expect(first).toContain('>Path tests<');
    expect(await renderAt('/monitoring/services/probes')).toContain('probes-body');
    expect(await renderAt('/monitoring/services/path-tests')).toContain('path-tests-body');
  });
});
