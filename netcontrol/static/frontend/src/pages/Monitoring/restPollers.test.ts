import { describe, expect, it } from 'vitest';

import type { RestPoller } from '@/api/restPollers';

import { mergeMetricOptions, parseRestEntries, restEntriesError, restMetricOptions, restPollerSummary } from './restPollers';

function poller(over: Partial<RestPoller>): RestPoller {
  return {
    id: 1,
    name: 'api',
    description: '',
    enabled: true,
    url: 'https://{address}/status',
    auth_header: 'Authorization',
    secret: '',
    has_secret: false,
    verify_tls: true,
    timeout_seconds: 10,
    entries_json: '[]',
    host_ids: [],
    group_ids: [],
    last_status: null,
    ...over,
  };
}

describe('REST poller helpers', () => {
  const entries = JSON.stringify([
    { path: '$.cpu', metric_name: 'api_cpu', label: 'CPU', type: 'gauge' },
    { path: '$.req', metric_name: 'api_req', label: '', type: 'counter' },
    { path: '$.disks[*].used', metric_name: 'disk', label: 'Disk', type: 'gauge', aggregate: 'sum' },
    { path: '$.ver', metric_name: 'ver', label: 'Version', type: 'text' },
  ]);

  it('parses entries and ignores what is not one', () => {
    expect(parseRestEntries('nope')).toEqual([]);
    expect(parseRestEntries('[{"path": "$.a"}, 3]')).toEqual([]);
    expect(parseRestEntries(entries).map((e) => e.metric_name)).toEqual(['api_cpu', 'api_req', 'disk', 'ver']);
  });

  it('checks the mappings text before it is sent', () => {
    expect(restEntriesError('{')).toMatch(/valid JSON/);
    expect(restEntriesError('[]')).toMatch(/at least one/);
    expect(restEntriesError('[{"path": "", "metric_name": "a"}]')).toMatch(/path/);
    expect(restEntriesError('[{"path": "$.a", "metric_name": "Bad"}]')).toMatch(/metric_name/);
    expect(restEntriesError(entries)).toBe('');
  });

  it('offers the metrics of enabled pollers, text entries left out, OID profiles first', () => {
    const rest = restMetricOptions([poller({ entries_json: entries }), poller({ id: 2, enabled: false, entries_json: '[{"path":"$.x","metric_name":"off","type":"gauge"}]' })]);
    expect(rest).toEqual([
      { value: 'custom_api_cpu', label: 'CPU (REST poller)' },
      { value: 'custom_api_req', label: 'api_req per second (REST poller)' },
      { value: 'custom_disk', label: 'Disk (REST poller, sum of rows)' },
    ]);
    const merged = mergeMetricOptions([{ value: 'custom_api_cpu', label: 'CPU (custom OID)' }], rest);
    expect(merged.map((o) => o.label)).toEqual(['api_req per second (REST poller)', 'CPU (custom OID)', 'Disk (REST poller, sum of rows)']);
  });

  it('summarizes a poller', () => {
    expect(restPollerSummary(poller({ entries_json: entries, host_ids: [1], group_ids: [2, 3] }))).toBe(
      '4 values · assigned to 2 groups, 1 device',
    );
  });
});
