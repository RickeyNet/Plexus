import { describe, expect, it } from 'vitest';

import { parseDetailId, pathTestPath, probePath, servicePath } from './serviceMonitoringPaths';

describe('serviceMonitoringPaths', () => {
  it('builds the detail URL of a service, probe and path test', () => {
    expect(servicePath(6)).toBe('/monitoring/services?service=6');
    expect(probePath('4')).toBe('/monitoring/services/probes?probe=4');
    expect(pathTestPath(3)).toBe('/monitoring/services/path-tests?path_test=3');
  });

  it('falls back to the list for an id that is not a positive whole number', () => {
    expect(probePath('')).toBe('/monitoring/services/probes');
    expect(probePath(null)).toBe('/monitoring/services/probes');
    expect(servicePath('x1')).toBe('/monitoring/services');
    expect(pathTestPath(0)).toBe('/monitoring/services/path-tests');
    expect(parseDetailId('12')).toBe(12);
    expect(parseDetailId('-1')).toBeNull();
    expect(parseDetailId('99999999999999999999')).toBeNull();
  });
});
