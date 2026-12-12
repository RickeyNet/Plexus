import { useState } from 'react';

import { useParamFilter } from './useLinkedParam';

/**
 * The page offset of a server-paged list, back at 0 whenever `filter`
 * changes (compared as JSON), so a new search or filter starts on the first
 * page. Resets during render (prev-value guard), not in an effect, so no
 * request is sent for the old offset with the new filter.
 */
export function useFilterOffset(filter: unknown): [number, (offset: number) => void] {
  const key = JSON.stringify(filter);
  const [state, setState] = useState({ key, offset: 0 });
  if (state.key !== key) {
    setState({ key, offset: 0 });
  }
  const offset = state.key === key ? state.offset : 0;
  return [offset, (next: number) => setState({ key, offset: next })];
}

/** A page offset from the URL: a whole number above 0, else null (the first page). */
export function parsePageOffset(value: string | null): number | null {
  if (!value || !/^\d{1,9}$/.test(value)) return null;
  const n = Number(value);
  return n > 0 ? n : null;
}

/**
 * `useFilterOffset` with the offset kept in the query parameter `name`, so
 * Back from a detail returns to the same page (monitoring-ux rule 7). A
 * filter change during this visit shows the first page until the pager
 * moves again; the page's filter setters also drop the parameter, so a URL
 * never pairs a new filter with an old page.
 */
export function useFilterOffsetParam(filter: unknown, name = 'offset'): [number, (offset: number) => void] {
  const [param, setParam] = useParamFilter(name, parsePageOffset);
  const key = JSON.stringify(filter);
  const [state, setState] = useState({ key, reset: false });
  if (state.key !== key) {
    setState({ key, reset: true });
  }
  const offset = state.key === key && !state.reset ? (param ?? 0) : 0;
  return [
    offset,
    (next: number) => {
      setState({ key, reset: false });
      setParam(next > 0 ? String(next) : null);
    },
  ];
}
