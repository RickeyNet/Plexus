import { describe, expect, it } from 'vitest';

import { isSearchShortcut, searchShortcutLabel, searchTerm } from './headerSearch';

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
