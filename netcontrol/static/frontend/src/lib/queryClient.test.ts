import { MutationObserver, QueryObserver } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { clearSessionCaches, createAppQueryClient, MUTATION_GC_MS } from './queryClient';

const STATUS = ['auth', 'status'];

afterEach(() => {
  vi.useRealTimers();
});

describe('the application query client', () => {
  it('lets go of a save and its request once nothing shows it', async () => {
    vi.useFakeTimers();
    const client = createAppQueryClient();
    const observer = new MutationObserver(client, { mutationFn: async (_vars: { password: string }) => ({ ok: true }) });
    const stop = observer.subscribe(() => {});

    await observer.mutate({ password: 'invented-secret' });
    expect(JSON.stringify(client.getMutationCache().getAll().map((m) => m.state.variables))).toContain(
      'invented-secret',
    );

    // What closing the form does.
    stop();
    await vi.advanceTimersByTimeAsync(MUTATION_GC_MS);
    expect(client.getMutationCache().getAll()).toEqual([]);
  });
});

describe('clearSessionCaches', () => {
  it('drops every query but the kept one, and every mutation', async () => {
    const client = createAppQueryClient();
    client.setQueryData(STATUS, { authenticated: false });
    client.setQueryData(['inventory', 'hosts'], [{ hostname: 'core-sw-01' }]);
    client.setQueryData(['auth', 'config'], { radius: { server: '192.0.2.10' } });
    await client
      .getMutationCache()
      .build(client, { mutationFn: async (_vars: { secret: string }) => ({ ok: true }) })
      .execute({ secret: 'invented-secret' });

    clearSessionCaches(client, STATUS);

    expect(client.getQueryCache().getAll().map((q) => q.queryKey)).toEqual([STATUS]);
    expect(client.getQueryData(STATUS)).toEqual({ authenticated: false });
    expect(client.getMutationCache().getAll()).toEqual([]);
  });

  it('empties a query still on screen and reads it again', async () => {
    const client = createAppQueryClient();
    const answers = ['of the last user', 'of this user'];
    const queryFn = vi.fn(async () => answers.shift());
    const observer = new QueryObserver(client, { queryKey: ['dashboard'], queryFn });
    const stop = observer.subscribe(() => {});
    await vi.waitFor(() => expect(observer.getCurrentResult().data).toBe('of the last user'));

    clearSessionCaches(client, STATUS);

    expect(observer.getCurrentResult().data).toBeUndefined();
    await vi.waitFor(() => expect(observer.getCurrentResult().data).toBe('of this user'));
    expect(queryFn).toHaveBeenCalledTimes(2);
    stop();
  });
});
