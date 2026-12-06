import { describe, expect, it } from 'vitest';

import { customMetricOptions, oidMappingsError, parseOidEntries } from './oidProfiles';

const tcp = { oid: '1.3.6.1.2.1.6.9.0', metric_name: 'tcp_estab', label: 'TCP connections', type: 'gauge' };
const udp = { oid: '1.3.6.1.2.1.7.1.0', metric_name: 'udp_in', label: '', type: 'counter' };

describe('parseOidEntries', () => {
  it('reads the entries and skips what is not one', () => {
    const json = JSON.stringify([tcp, 'x', null, { oid: '1.3.6.1.2.1.1.3.0' }, { metric_name: 'm' }]);
    expect(parseOidEntries(json)).toEqual([tcp, { oid: '', metric_name: 'm', label: '', type: 'gauge' }]);
  });

  it('is empty for invalid JSON or a non-list', () => {
    expect(parseOidEntries('not json')).toEqual([]);
    expect(parseOidEntries('{"a": 1}')).toEqual([]);
    expect(parseOidEntries(undefined)).toEqual([]);
  });
});

describe('oidMappingsError', () => {
  it('accepts a list of entries that name an oid and a metric, and an empty list', () => {
    expect(oidMappingsError(JSON.stringify([tcp, udp]))).toBe('');
    expect(oidMappingsError('[]')).toBe('');
    expect(oidMappingsError('')).toBe('');
  });

  it('refuses text that is no JSON list', () => {
    expect(oidMappingsError('[{')).toBe('OID mappings must be valid JSON');
    expect(oidMappingsError(JSON.stringify(tcp))).toBe('OID mappings must be a JSON list');
  });

  it('names the first entry that is no mapping', () => {
    expect(oidMappingsError(JSON.stringify([tcp, 'x']))).toBe('OID mapping 2 must be an object');
    expect(oidMappingsError(JSON.stringify([tcp, [udp]]))).toBe('OID mapping 2 must be an object');
    expect(oidMappingsError(JSON.stringify([{ ...tcp, oid: ' ' }]))).toBe('OID mapping 1 needs "oid"');
    expect(oidMappingsError(JSON.stringify([tcp, { oid: udp.oid }]))).toBe('OID mapping 2 needs "metric_name"');
  });

  it('leaves the rules for the values to the server', () => {
    expect(oidMappingsError(JSON.stringify([{ ...tcp, metric_name: 'TCP', type: 'rate' }]))).toBe('');
  });
});

describe('customMetricOptions', () => {
  it('offers each custom metric once, the first profile by id naming it', () => {
    const profiles = [
      { id: 2, name: 'b', oids_json: JSON.stringify([{ ...tcp, label: 'Later label' }]) },
      { id: 1, name: 'a', oids_json: JSON.stringify([tcp, udp]) },
      { id: 3, name: 'broken', oids_json: 'not json' },
    ];
    expect(customMetricOptions(profiles)).toEqual([
      { value: 'custom_tcp_estab', label: 'TCP connections (custom OID)' },
      { value: 'custom_udp_in', label: 'udp_in per second (custom OID)' },
    ]);
  });
});
