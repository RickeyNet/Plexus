// The header search box's keyboard rules, kept apart from the component so
// they can be unit tested without a DOM.

/** Fewest characters the server searches for. */
export const SEARCH_MIN_LENGTH = 2;

/** The parts of a key event the shortcut check reads. */
export interface KeyLike {
  key: string;
  ctrlKey?: boolean;
  metaKey?: boolean;
  altKey?: boolean;
  /** The element the key was pressed in, to leave typing in a field alone. */
  target?: EventTarget | { tagName?: string; isContentEditable?: boolean } | null;
}

/**
 * Whether the key opens the search: Ctrl+K or Cmd+K anywhere, or "/" outside
 * a text field.
 */
export function isSearchShortcut(e: KeyLike): boolean {
  if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 'k') return true;
  if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return false;
  const target = e.target as { tagName?: string; isContentEditable?: boolean } | null | undefined;
  const tag = (target?.tagName ?? '').toUpperCase();
  return !(tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target?.isContentEditable);
}

/** The shortcut name to show: Cmd+K on Apple devices, Ctrl+K elsewhere. */
export function searchShortcutLabel(platform?: string): string {
  const p = platform ?? (typeof navigator !== 'undefined' ? navigator.platform : '');
  return /^(mac|iphone|ipad|ipod)/i.test(p) ? 'Cmd+K' : 'Ctrl+K';
}

/** The text to search for: trimmed, or null while it is too short to search. */
export function searchTerm(text: string): string | null {
  const t = text.trim();
  return t.length >= SEARCH_MIN_LENGTH ? t : null;
}

/** What pressing Escape in the box does: close the list, and swallow the key only when it was open. */
export function escapeAction(open: boolean): { close: true; preventDefault: boolean } {
  return { close: true, preventDefault: open };
}

/** The line shown when the list has no results. */
export function emptyListMessage(state: { isError: boolean; isFetching: boolean }): string {
  if (state.isError) return 'Search failed. Try again.';
  return state.isFetching ? 'Searching…' : 'No devices match.';
}
