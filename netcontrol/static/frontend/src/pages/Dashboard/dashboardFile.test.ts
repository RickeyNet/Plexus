import { describe, expect, it } from 'vitest';

import { ApiError } from '@/api/client';

import { dashboardFileName, importErrorText, parseDashboardFile } from './dashboardFile';

describe('dashboardFileName', () => {
  it('makes a safe name', () => {
    expect(dashboardFileName('Core / edge view')).toBe('dashboard-Core-edge-view.json');
    expect(dashboardFileName('')).toBe('dashboard.json');
  });
});

describe('parseDashboardFile', () => {
  it('reads an object, with or without a byte order mark', () => {
    expect(parseDashboardFile('{"format":"plexus-dashboard"}')).toEqual({ format: 'plexus-dashboard' });
    expect(parseDashboardFile('\ufeff{"a":1}')).toEqual({ a: 1 });
  });

  it('refuses text that is not one JSON object', () => {
    expect(() => parseDashboardFile('not json')).toThrow('not valid JSON');
    expect(() => parseDashboardFile('[1]')).toThrow('does not hold one dashboard');
    expect(() => parseDashboardFile('null')).toThrow('does not hold one dashboard');
    expect(() => parseDashboardFile('"x"')).toThrow('does not hold one dashboard');
  });
});

describe('importErrorText', () => {
  it('names the message and each field the server refused', () => {
    const body = { detail: { message: 'This is not a dashboard file.', fields: { name: 'Must be text.', 'panels[0].grid.w': 'Too big.' } } };
    const text = importErrorText(new ApiError(422, body, '422 This is not a dashboard file.'));
    expect(text).toBe('This is not a dashboard file.\nname: Must be text.\npanels[0].grid.w: Too big.');
  });

  it('keeps to eight fields and counts the rest', () => {
    const fields = Object.fromEntries(Array.from({ length: 10 }, (_, i) => [`f${i}`, 'bad']));
    const text = importErrorText(new ApiError(422, { detail: { message: 'No.', fields } }, '422 No.'));
    expect(text.split('\n')).toHaveLength(10);
    expect(text).toContain('and 2 more');
  });

  it('falls back to the plain message', () => {
    expect(importErrorText(new Error('Network down'))).toBe('Network down');
    expect(importErrorText('x')).toBe('The import failed.');
  });
});
