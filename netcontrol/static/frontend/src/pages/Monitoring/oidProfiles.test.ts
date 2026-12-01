import { describe, expect, it } from 'vitest';

import { customMetricOptions, parseOidEntries } from './oidProfiles';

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
