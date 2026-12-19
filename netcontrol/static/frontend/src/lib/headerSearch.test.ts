import { describe, expect, it } from 'vitest';

import { emptyListMessage, escapeAction, isSearchShortcut, searchShortcutLabel, searchTerm } from './headerSearch';

describe('searchShortcutLabel', () => {
  it('says Cmd+K on Apple devices and Ctrl+K elsewhere', () => {
    expect(searchShortcutLabel('MacIntel')).toBe('Cmd+K');
    expect(searchShortcutLabel('iPhone')).toBe('Cmd+K');
    expect(searchShortcutLabel('Win32')).toBe('Ctrl+K');
    expect(searchShortcutLabel('Linux x86_64')).toBe('Ctrl+K');
  });
});

describe('isSearchShortcut', () => {
  it('opens on Ctrl+K and Cmd+K, even from a field', () => {
    expect(isSearchShortcut({ key: 'k', ctrlKey: true, target: { tagName: 'INPUT' } })).toBe(true);
    expect(isSearchShortcut({ key: 'K', metaKey: true })).toBe(true);
  });

  it('opens on "/" outside a field only', () => {
    expect(isSearchShortcut({ key: '/', target: { tagName: 'DIV' } })).toBe(true);
    expect(isSearchShortcut({ key: '/', target: { tagName: 'INPUT' } })).toBe(false);
    expect(isSearchShortcut({ key: '/', target: { tagName: 'TEXTAREA' } })).toBe(false);
    expect(isSearchShortcut({ key: '/', target: { tagName: 'DIV', isContentEditable: true } })).toBe(false);
    expect(isSearchShortcut({ key: '/', ctrlKey: true })).toBe(false);
  });

  it('ignores other keys', () => {
    expect(isSearchShortcut({ key: 'k' })).toBe(false);
    expect(isSearchShortcut({ key: 'a', ctrlKey: true })).toBe(false);
  });
});

describe('searchTerm', () => {
  it('trims and needs two characters', () => {
    expect(searchTerm('  rtr ')).toBe('rtr');
    expect(searchTerm(' a ')).toBeNull();
    expect(searchTerm('')).toBeNull();
  });
});

describe('escapeAction', () => {
  it('closes the list and swallows Escape only while the list is open', () => {
    expect(escapeAction(true)).toEqual({ close: true, preventDefault: true });
    expect(escapeAction(false)).toEqual({ close: true, preventDefault: false });
  });
});

describe('emptyListMessage', () => {
  it('shows the failure message when the search errored, even while refetching', () => {
    expect(emptyListMessage({ isError: true, isFetching: false })).toBe('Search failed. Try again.');
    expect(emptyListMessage({ isError: true, isFetching: true })).toBe('Search failed. Try again.');
  });

  it('otherwise says searching or no match', () => {
    expect(emptyListMessage({ isError: false, isFetching: true })).toBe('Searching…');
    expect(emptyListMessage({ isError: false, isFetching: false })).toBe('No devices match.');
  });
});
