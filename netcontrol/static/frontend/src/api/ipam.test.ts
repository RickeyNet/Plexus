import { describe, expect, it } from 'vitest';

import { ipamExportUrl } from './ipam';

describe('ipamExportUrl', () => {
  it('asks for every subnet by default', () => {
    expect(ipamExportUrl()).toBe('/api/ipam/export');
    expect(ipamExportUrl(null, true, true)).toBe('/api/ipam/export');
  });

  it('carries the inventory group and the sources left out', () => {
    expect(ipamExportUrl(7, false, false)).toBe('/api/ipam/export?group_id=7&include_cloud=false&include_topology=false');
    expect(ipamExportUrl(null, true, false)).toBe('/api/ipam/export?include_topology=false');
    expect(ipamExportUrl(null, true, true, true)).toBe('/api/ipam/export?include_inferred=true');
  });
});
