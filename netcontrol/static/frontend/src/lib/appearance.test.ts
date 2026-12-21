// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import {
  applyNewUi,
  applyTheme,
  initAppearance,
  NEW_UI_KEY,
  readSavedNewUi,
  readSavedTheme,
  THEME_LABELS,
  THEME_KEY,
  VALID_THEMES,
} from './appearance';

describe('new interface switch', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute('data-ui');
  });
  afterEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute('data-ui');
  });

  it('is off by default and init leaves data-ui absent', () => {
    expect(readSavedNewUi()).toBe(false);
    initAppearance();
    expect(document.documentElement.hasAttribute('data-ui')).toBe(false);
    expect(localStorage.getItem(NEW_UI_KEY)).toBeNull();
  });

  it('applies and removes data-ui and saves the choice', () => {
    applyNewUi(true);
    expect(document.documentElement.getAttribute('data-ui')).toBe('next');
    expect(localStorage.getItem(NEW_UI_KEY)).toBe('on');
    expect(readSavedNewUi()).toBe(true);
    applyNewUi(false);
    expect(document.documentElement.hasAttribute('data-ui')).toBe(false);
    expect(readSavedNewUi()).toBe(false);
  });

  it('init applies a saved on value and ignores junk', () => {
    localStorage.setItem(NEW_UI_KEY, 'on');
    initAppearance();
    expect(document.documentElement.getAttribute('data-ui')).toBe('next');
    localStorage.setItem(NEW_UI_KEY, 'banana');
    expect(readSavedNewUi()).toBe(false);
  });
});

describe('vibrant themes', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute('data-theme');
  });

  it.each(['ion', 'plasma', 'pulse', 'lime'] as const)('accepts and applies %s', (key) => {
    expect(VALID_THEMES).toContain(key);
    expect(THEME_LABELS[key]).toBeTruthy();
    applyTheme(key);
    expect(document.documentElement.getAttribute('data-theme')).toBe(key);
    expect(localStorage.getItem(THEME_KEY)).toBe(key);
    expect(readSavedTheme()).toBe(key);
  });
});
