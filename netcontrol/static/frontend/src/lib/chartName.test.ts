import { describe, expect, it } from 'vitest';

import { chartDownloadName } from './chartName';

describe('chartDownloadName', () => {
  it('uses the caller name when given', () => {
    expect(chartDownloadName('CPU % edge-sw1', [{ name: 'CPU' }], '%')).toBe('CPU % edge-sw1');
  });
  it('falls back to the axis name and first series', () => {
    expect(chartDownloadName(undefined, [{ name: 'eth0' }, { name: 'eth1' }], 'bps')).toBe('bps eth0');
    expect(chartDownloadName('  ', [{ name: 'eth0' }])).toBe('eth0');
  });
  it('falls back to chart with nothing to go on', () => {
    expect(chartDownloadName(undefined, [])).toBe('chart');
  });
});
