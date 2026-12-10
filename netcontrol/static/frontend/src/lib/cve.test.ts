import { describe, expect, it } from 'vitest';

import { cveUrl } from './cve';

describe('cveUrl', () => {
  it('links a CVE ID to its record and nothing else', () => {
    expect(cveUrl('CVE-2026-0001')).toBe('https://www.cve.org/CVERecord?id=CVE-2026-0001');
    for (const other of ['', 'CVE-2026-1', 'GHSA-aaaa-bbbb-cccc', 'CVE-2026-0001&x=1', ' CVE-2026-0001']) {
      expect(cveUrl(other)).toBe('');
    }
  });
});
