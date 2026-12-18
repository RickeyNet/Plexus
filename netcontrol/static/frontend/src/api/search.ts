import { useQuery } from '@tanstack/react-query';

import { apiRequest } from './client';

/** One header search result. `path` is the page it opens. */
export interface SearchResult {
  kind: 'device' | 'interface' | 'address' | 'mac' | 'alert' | 'site' | 'integration';
  id: number;
  title: string;
  detail: string;
  path: string;
}

export interface SearchResponse {
  query: string;
  results: SearchResult[];
}

/** What the header search finds for `term` (null: nothing to search for). */
export function useGlobalSearch(term: string | null) {
  return useQuery({
    queryKey: ['search', term],
    queryFn: ({ signal }) => apiRequest<SearchResponse>(`/search?${new URLSearchParams({ q: term ?? '' })}`, { signal }),
    enabled: term !== null,
    staleTime: 15_000,
  });
}
