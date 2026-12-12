import { useCallback, useState } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router';

/**
 * A query parameter that links into a page with something already open (a
 * dialog, a form): its value, or null when absent, and a function that drops
 * it from the URL (`replace`, so Back does not reopen it). Call the drop when
 * the linked thing closes, so a reload does not open it again.
 */
export function useLinkedParam(name: string): [string | null, () => void] {
  const [searchParams, setSearchParams] = useSearchParams();
  const value = searchParams.get(name);
  const clear = useCallback(() => {
    setSearchParams(
      (current) => {
        if (!current.has(name)) return current;
        const next = new URLSearchParams(current);
        next.delete(name);
        return next;
      },
      { replace: true },
    );
  }, [name, setSearchParams]);
  return [value, clear];
}

// The last parameters written and the location they were written on. The
// router applies a URL change in a transition, so a second write before the
// first has landed (still the same location) builds on the first rather than
// on the parameters the page last rendered, and keeps both.
let pendingWrite: { key: string; params: URLSearchParams } | null = null;

/**
 * A setter of several query parameters at once (null or '' drops one), with
 * `replace` and the `#anchor` dropped, so changing filters on the page
 * neither adds history entries nor scrolls back to the anchor.
 */
export function useSetParams(): (changes: Record<string, string | null>) => void {
  const [searchParams] = useSearchParams();
  const { pathname, key } = useLocation();
  const navigate = useNavigate();
  return useCallback(
    (changes: Record<string, string | null>) => {
      const params = new URLSearchParams(pendingWrite?.key === key ? pendingWrite.params : searchParams);
      for (const [name, next] of Object.entries(changes)) {
        if (next == null || next === '') params.delete(name);
        else params.set(name, next);
      }
      pendingWrite = { key, params };
      const search = params.toString();
      void navigate({ pathname, search: search ? `?${search}` : '' }, { replace: true });
    },
    [key, navigate, pathname, searchParams],
  );
}

/**
 * A filter kept in a query parameter, for a panel other pages (or other
 * panels of the same page) link to already filtered: the parsed value (null
 * when absent or not a value `parse` accepts, so a bad link shows the
 * panel unfiltered) and a setter that writes the parameter (null drops it)
 * as `useSetParams` does.
 */
export function useParamFilter<T>(
  name: string,
  parse: (value: string | null) => T | null,
): [T | null, (value: string | null) => void] {
  const [searchParams] = useSearchParams();
  const setParams = useSetParams();
  const value = parse(searchParams.get(name));
  const set = useCallback((next: string | null) => setParams({ [name]: next }), [name, setParams]);
  return [value, set];
}

/**
 * A row detail whose URL is a query parameter of the page listing it
 * (`?probe=<id>`): the parsed value, `open` (pushes a history entry, so
 * Back closes the detail; other parameters and the hash kept) and `close`
 * (drops the parameter as `useSetParams` does).
 */
export function useDetailParam<T>(
  name: string,
  parse: (value: string | null) => T | null,
): { value: T | null; open: (value: string | number) => void; close: () => void } {
  const [value, set] = useParamFilter(name, parse);
  const location = useLocation();
  const navigate = useNavigate();
  const open = useCallback(
    (next: string | number) => {
      const params = new URLSearchParams(location.search);
      params.set(name, String(next));
      void navigate({ pathname: location.pathname, search: `?${params.toString()}`, hash: location.hash });
    },
    [location.hash, location.pathname, location.search, name, navigate],
  );
  const close = useCallback(() => set(null), [set]);
  return { value, open, close };
}

/**
 * A text box kept in a query parameter (a search box): its text, at most
 * `maxLength` characters, and a setter that writes the parameter too. The
 * box keeps its own state: the router applies a URL change in a
 * transition, and a box bound straight to the URL would drop keystrokes.
 * A change of the parameter from elsewhere (a link) replaces the text.
 */
export function useParamText(name: string, maxLength = 200): [string, (text: string) => void] {
  const [fromUrl, setParam] = useParamFilter(name, (v) => (v ?? '').slice(0, maxLength));
  const urlText = fromUrl ?? '';
  const [text, setText] = useState(urlText);
  const [seen, setSeen] = useState(urlText);
  if (urlText !== seen) {
    setSeen(urlText);
    if (urlText !== text) setText(urlText);
  }
  const set = useCallback(
    (next: string) => {
      setText(next);
      setParam(next);
    },
    [setParam],
  );
  return [text, set];
}
