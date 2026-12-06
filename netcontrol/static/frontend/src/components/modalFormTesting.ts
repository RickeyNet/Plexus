import { expect } from 'vitest';

/** The attributes of the button labelled `label` in rendered markup. */
export function buttonAttrs(html: string, label: string): string {
  return new RegExp(`<button ([^>]*)>${label}</button>`).exec(html)?.[1] ?? '';
}

/**
 * For the tests of a dialog built on `ModalForm`: the button labelled
 * `primary` submits the dialog's form, and every other button is
 * `type="button"`, so it does not submit too.
 */
export function expectFormWiring(html: string, primary: string): void {
  const formId = /<form id="([^"]+)"/.exec(html)?.[1];
  expect(formId).toBeTruthy();
  const attrs = buttonAttrs(html, primary);
  expect(attrs).toContain('type="submit"');
  expect(attrs).toContain(`form="${formId}"`);
  const others = [...html.matchAll(/<button ([^>]*)>/g)].map((m) => m[1]).filter((a) => !a.includes('form='));
  for (const other of others) expect(other).toContain('type="button"');
}
