/** Download links for the Software > Versions toolbar. */
import { describe, expect, it } from 'vitest';

import { softwareExportUrl } from './software';

describe('softwareExportUrl', () => {
  it('exports all devices when filters are absent or cleared', () => {
    expect(softwareExportUrl()).toBe('/api/software/export');
    expect(softwareExportUrl({ search: '  ', platform: '', source: '', eolFilter: '' })).toBe('/api/software/export');
  });

  it('trims the search and encodes it as a single value', () => {
    expect(softwareExportUrl({ search: '  edge + core & lab#1  ' })).toBe(
      '/api/software/export?search=edge+%2B+core+%26+lab%231',
    );
  });

  it('filters by platform alone', () => {
    expect(softwareExportUrl({ platform: 'ios' })).toBe('/api/software/export?platform=ios');
  });

  it('keeps the platform filter in browsers without URLSearchParams.size', () => {
    const proto = URLSearchParams.prototype;
    const size = Object.getOwnPropertyDescriptor(proto, 'size');
    try {
      expect(Reflect.deleteProperty(proto, 'size')).toBe(true);
      expect(softwareExportUrl({ platform: 'ios' })).toBe('/api/software/export?platform=ios');
    } finally {
      if (size) Object.defineProperty(proto, 'size', size);
    }
  });

  it('filters by source alone', () => {
    expect(softwareExportUrl({ source: 'meraki' })).toBe('/api/software/export?source=meraki');
  });

  it('sends the combined end-of-life status alone', () => {
    expect(softwareExportUrl({ eolFilter: 'end_of_sale' })).toBe('/api/software/export?eol_status=end_of_sale');
  });

  it('combines all four toolbar filters', () => {
    expect(softwareExportUrl({ platform: 'ios', source: 'inventory', search: 'edge-1', eolFilter: 'unknown' })).toBe(
      '/api/software/export?platform=ios&source=inventory&search=edge-1&eol_status=unknown',
    );
  });
});
