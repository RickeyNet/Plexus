import { QueryClient, QueryClientProvider, type UseMutationResult } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { useCreateRemotePoller, useRotateRemotePollerToken } from './remotePollers';
import { useChangeServerAgent } from './serverAgents';
import { useCreateMcpToken } from './settings';

const TOKEN = 'plx_test_shown_once_token';

afterEach(() => {
  vi.unstubAllGlobals();
});

type AnyMutation = UseMutationResult<unknown, Error, never, unknown>;

/** The hook's mutation, taken from one render (no effects run, as in the existing hook tests). */
function grab(client: QueryClient, useHook: () => unknown): AnyMutation {
  let result: AnyMutation | undefined;
  function Probe() {
    result = useHook() as AnyMutation;
    return null;
  }
  renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <Probe />
    </QueryClientProvider>,
  );
  if (!result) throw new Error('hook did not render');
  return result;
}

const CASES: { name: string; useHook: () => unknown; variables: unknown }[] = [
  { name: 'create remote poller', useHook: useCreateRemotePoller, variables: { name: 'Site A', description: '' } },
  { name: 'rotate remote poller token', useHook: useRotateRemotePollerToken, variables: 3 },
  {
    name: 'create MCP token',
    useHook: useCreateMcpToken,
    variables: { name: 'bot', owner_user_id: 1, categories: [], expires_at: '2027-01-01' },
  },
  { name: 'enrol server agent', useHook: useChangeServerAgent, variables: { hostId: 7, action: 'enroll' } },
];

describe('mutations that answer with a token shown once', () => {
  it.each(CASES)('$name: the token leaves the mutation cache once the consumer is gone', async ({ useHook, variables }) => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ token: TOKEN, poller: { id: 3, name: 'Site A' }, host_id: 7 }), {
          headers: { 'content-type': 'application/json' },
        }),
      ),
    );
    const client = new QueryClient();
    const mutation = grab(client, useHook);

    await mutation.mutateAsync(variables as never);
    expect(JSON.stringify(client.getMutationCache().getAll().map((m) => m.state.data))).toContain(TOKEN);

    // What unmounting the dialog does: the observer lets go of the mutation.
    mutation.reset();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(client.getMutationCache().getAll()).toEqual([]);
  });
});
