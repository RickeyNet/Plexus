// @vitest-environment jsdom
// Follow scheduled job notices through the Jobs page to the real output window.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { expect, it, vi } from 'vitest';

import { DialogProvider } from '@/components/DialogProvider';

import { Jobs } from './Jobs';

it('clears the job link on close and follows another link without resetting the list', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(['auth', 'status'], { feature_access: ['jobs'] });
  client.setQueryData(['job-queue'], { running: 0, queued: 0 });
  client.setQueryData(['saved-jobs'], []);
  // The linked runs need not be in the first page of recent jobs.
  client.setQueryData(['jobs', 100], []);
  for (const id of [12, 41, 52]) {
    client.setQueryData(['job', id], { id, status: 'success' });
    client.setQueryData(['job-events', id], [{ message: `Output of run ${id}`, timestamp: '2026-11-14 08:01:00' }]);
  }
  const router = createMemoryRouter([{ path: '/jobs', element: <Jobs /> }], {
    initialEntries: ['/jobs?job=12'],
  });
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  const dialog = () => document.querySelector('[role="dialog"]');
  try {
    await act(async () => root.render(
      <QueryClientProvider client={client}>
        <DialogProvider><RouterProvider router={router} /></DialogProvider>
      </QueryClientProvider>,
    ));
    expect(dialog()?.getAttribute('aria-label')).toBe('Job #12');
    await act(async () => dialog()!.querySelector<HTMLButtonElement>('[aria-label="Close"]')!.click());
    expect(dialog()).toBeNull();
    expect(router.state.location).toMatchObject({ pathname: '/jobs', search: '' });
    expect(router.state.historyAction).toBe('REPLACE');

    await act(async () => router.navigate('/jobs?job=41&source=notice'));
    expect(dialog()?.getAttribute('aria-label')).toBe('Job #41');
    expect(dialog()?.textContent).toContain('Output of run 41');

    await act(async () => dialog()!.querySelector<HTMLButtonElement>('[aria-label="Close"]')!.click());
    expect(router.state.location.search).toBe('?source=notice');
    const filter = document.querySelector<HTMLSelectElement>('[aria-label="Filter by status"]')!;
    await act(async () => {
      filter.value = 'failed';
      filter.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(dialog()).toBeNull();

    await act(async () => router.navigate('/jobs?job=52'));
    expect(dialog()?.getAttribute('aria-label')).toBe('Job #52');
    expect(dialog()?.textContent).toContain('Output of run 52');
    expect(document.querySelector<HTMLSelectElement>('[aria-label="Filter by status"]')?.value).toBe('failed');

    await act(async () => router.navigate('/jobs?job=invalid'));
    expect(dialog()).toBeNull();
  } finally {
    await act(async () => root.unmount());
    host.remove();
    router.dispose();
    client.clear();
    vi.unstubAllGlobals();
  }
});
