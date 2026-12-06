import { QueryClient, hashKey, type QueryKey } from '@tanstack/react-query';

/**
 * How long a finished mutation nobody observes stays in the cache. The
 * request of a save can hold a secret (a password, a shared secret, a
 * credential), so it does not wait out the library's five minutes.
 */
export const MUTATION_GC_MS = 1_000;

/** The application's query client (main.tsx). */
export function createAppQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: 1,
        refetchOnWindowFocus: false,
        staleTime: 30_000,
      },
      mutations: {
        gcTime: MUTATION_GC_MS,
      },
    },
  });
}

/**
 * Drop what one user's session left in the client: every query but `keep`
 * and every mutation. A query still on screen is emptied and read again,
 * as whoever is signed in now.
 */
export function clearSessionCaches(client: QueryClient, keep: QueryKey): void {
  const kept = hashKey(keep);
  client.removeQueries({ type: 'inactive', predicate: (query) => query.queryHash !== kept });
  void client.resetQueries({ predicate: (query) => query.queryHash !== kept });
  client.getMutationCache().clear();
}
