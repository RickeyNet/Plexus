// Row selection of a filtered table or list (a checkbox per row and a
// tri-state header checkbox): the keys ticked, narrowed while rendering to
// the rows listed now, so no effect has to reset it.

import { useMemo, useState } from 'react';

/** What the header checkbox shows of the rows listed: none, some (indeterminate) or all ticked. */
export type HeaderCheck = 'none' | 'some' | 'all';

/**
 * The selection in effect: the keys ticked that are listed now. A row that a
 * filter or a refetch takes away is not selected while it is not listed.
 */
export function listedSelection<K>(picked: ReadonlySet<K>, listed: readonly K[]): Set<K> {
  return new Set(listed.filter((k) => picked.has(k)));
}

/** `selected` with `key` ticked (`on`) or cleared. */
export function withKey<K>(selected: ReadonlySet<K>, key: K, on: boolean): Set<K> {
  const next = new Set(selected);
  if (on) next.add(key);
  else next.delete(key);
  return next;
}

/** The header checkbox state for `selectedCount` of `listedCount` rows ticked. */
export function headerCheck(selectedCount: number, listedCount: number): HeaderCheck {
  if (selectedCount === 0 || listedCount === 0) return 'none';
  return selectedCount >= listedCount ? 'all' : 'some';
}

export interface RowSelection<K> {
  /** The rows ticked among those listed now. */
  selected: ReadonlySet<K>;
  header: HeaderCheck;
  toggle: (key: K, on: boolean) => void;
  /** Ticks every row listed now, or clears them all. */
  toggleAll: (on: boolean) => void;
  clear: () => void;
  /** Unticks these keys and keeps the rest of the selection. */
  deselect: (keys: Iterable<K>) => void;
}

/**
 * Selection over the rows `listed` (their keys, in a stable array). Ticking
 * starts from the selection in effect, so rows hidden at that moment are
 * dropped rather than kept out of sight.
 */
export function useRowSelection<K>(listed: readonly K[]): RowSelection<K> {
  const [picked, setPicked] = useState<ReadonlySet<K>>(() => new Set());
  const selected = useMemo(() => listedSelection(picked, listed), [picked, listed]);
  return {
    selected,
    header: headerCheck(selected.size, listed.length),
    toggle: (key, on) => setPicked(withKey(selected, key, on)),
    toggleAll: (on) => setPicked(new Set(on ? listed : [])),
    clear: () => setPicked(new Set()),
    deselect: (keys) =>
      setPicked((prev) => {
        const drop = new Set(keys);
        return new Set([...prev].filter((k) => !drop.has(k)));
      }),
  };
}
