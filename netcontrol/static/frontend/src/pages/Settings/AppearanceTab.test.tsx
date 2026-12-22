// @vitest-environment jsdom
// Settings.test.tsx stubs this tab, so the new-interface checkbox is checked here.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { NEW_UI_KEY } from '@/lib/appearance';

import { AppearanceTab } from './AppearanceTab';

let root: Root;
let host: HTMLElement;

const reset = () => {
  localStorage.clear();
  document.documentElement.removeAttribute('data-ui');
};

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  reset();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  reset();
});

describe('AppearanceTab new interface checkbox', () => {
  it('renders unchecked and toggles the root attribute and the saved choice', async () => {
    await act(async () => root.render(<AppearanceTab />));
    const box = host.querySelector<HTMLInputElement>('#appearance-new-ui')!;
    expect(box.checked).toBe(false);
    expect(host.textContent).toContain('Try the new interface');
    expect(document.documentElement.hasAttribute('data-ui')).toBe(false);

    await act(async () => box.click());
    expect(box.checked).toBe(true);
    expect(document.documentElement.getAttribute('data-ui')).toBe('next');
    expect(localStorage.getItem(NEW_UI_KEY)).toBe('on');

    await act(async () => box.click());
    expect(box.checked).toBe(false);
    expect(document.documentElement.hasAttribute('data-ui')).toBe(false);
    expect(localStorage.getItem(NEW_UI_KEY)).toBe('off');
  });

  it('starts checked when the choice was saved', async () => {
    localStorage.setItem(NEW_UI_KEY, 'on');
    await act(async () => root.render(<AppearanceTab />));
    expect(host.querySelector<HTMLInputElement>('#appearance-new-ui')!.checked).toBe(true);
  });
});
