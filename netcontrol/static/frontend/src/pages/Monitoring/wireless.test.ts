import { describe, expect, it } from 'vitest';

import type { AccessPoint, AccessPointSample } from '@/api/wireless';

import {
  apAlertsLink,
  apReasons,
  apStateCounts,
  clientPoints,
  controllerKey,
  filterAccessPoints,
  parseApId,
  parseApState,
  radioText,
  utilizationSeries,
  utilizationTone,
} from './wireless';

function ap(over: Partial<AccessPoint>): AccessPoint {
  return {
    id: 1,
    source: 'snmp',
    vendor: 'cisco',
    host_id: 3,
    org_ref: null,
    controller: 'wlc-1',
    name: 'ap-lobby',
    mac: '00:11:22:33:44:01',
    model: 'AIR-AP-EXAMPLE',
    serial: 'SN1',
    location: 'Floor 2',
    network: '',
    state: 'up',
    raw_status: 'associated',
    missing: false,
    clients: 7,
    radios: [],
    max_utilization: null,
    joined_seconds: 3600,
    alerting: [],
    first_seen: null,
    last_seen: null,
    state_since: null,
    ...over,
  };
}

const APS = [
  ap({ id: 1 }),
  ap({ id: 2, name: 'ap-hall', state: 'down', raw_status: 'not joined (absent from the controller)', missing: true }),
  ap({ id: 3, name: 'mr-cafe', source: 'meraki', vendor: 'meraki', host_id: null, org_ref: 5, controller: 'Example Org', network: 'Branch One' }),
  ap({ id: 4, name: 'ap-store', state: 'disabled', raw_status: 'disabled' }),
];

describe('wireless helpers', () => {
  it('keys an AP by its controller host or Meraki source', () => {
    expect(controllerKey(APS[0])).toBe('host:3');
    expect(controllerKey(APS[2])).toBe('meraki:5');
  });

  it('filters by controller, state and search', () => {
    expect(filterAccessPoints(APS, { controller: 'host:3', state: '', search: '' }).map((a) => a.id)).toEqual([1, 2, 4]);
    expect(filterAccessPoints(APS, { controller: '', state: 'down', search: '' }).map((a) => a.id)).toEqual([2]);
    expect(filterAccessPoints(APS, { controller: '', state: '', search: 'branch' }).map((a) => a.id)).toEqual([3]);
    expect(filterAccessPoints(APS, { controller: 'meraki:5', state: 'up', search: 'cafe' }).map((a) => a.id)).toEqual([3]);
  });

  it('counts the states', () => {
    const counts = apStateCounts(APS);
    expect(counts['']).toBe(4);
    expect(counts.up).toBe(2);
    expect(counts.down).toBe(1);
    expect(counts.disabled).toBe(1);
  });

  it('words radios and states', () => {
    expect(radioText({ slot: '1', band: '5 GHz', channel: 36, utilization: 41.6, clients: 3 })).toBe('5 GHz ch 36: 42%');
    expect(radioText({ slot: '5', band: '5 GHz', channel: null, utilization: null, clients: null })).toBe('5 GHz');
    expect(radioText({ slot: '1', band: '', channel: null, utilization: null, clients: null })).toBe('-');
    expect(radioText({ slot: '0', band: '2.4 GHz', channel: 6, utilization: null, clients: 0, enabled: false })).toBe('2.4 GHz: off');
    expect(radioText({ slot: '2', band: '', channel: null, utilization: null, clients: 0, enabled: false })).toBe('Radio 2: off');
    expect(radioText({ slot: '1', band: '5 GHz', channel: 36, utilization: 12, clients: 3, enabled: true })).toBe('5 GHz ch 36: 12%');
  });

  it('says why an AP is down or busy, against what and since when', () => {
    const limits = { utilThreshold: 80, clientsThreshold: 40 };
    expect(apReasons(APS[0], limits)).toEqual([]);
    expect(apReasons(APS[1], limits)).toEqual([
      'Not in the controller\'s last read · controller reports "not joined (absent from the controller)"',
    ]);
    const now = Date.parse('2026-03-01T12:00:00Z');
    const down = ap({ state: 'down', raw_status: 'radio fault', state_since: '2026-03-01 10:00:00', alerting: ['down'] });
    const [line] = apReasons(down, limits, now);
    expect(line).toMatch(/^Down · controller reports "radio fault" · since .+ \(2h ago\) · alert open$/);
    const busy = ap({ max_utilization: 91.6, clients: 45, alerting: ['util', 'clients'] });
    expect(apReasons(busy, limits)).toEqual([
      'Busiest radio channel utilization 92% against 80% · alert open',
      '45 clients against 40 · alert open',
    ]);
    // Without a client threshold, a busy AP with no open alert says nothing of its clients.
    expect(apReasons(ap({ clients: 45 }), { utilThreshold: 80 })).toEqual([]);
    expect(apReasons(APS[3], limits)).toEqual(['Disabled on its controller · controller reports "disabled"']);
  });

  it('links an AP to its alerts and reads its id and state from the URL', () => {
    // By the AP's id, never its name: a rename or a look-alike changes nothing.
    expect(apAlertsLink(APS[0])).toBe('/monitoring/alerts?subject_kind=ap&subject_ref=1&about=ap-lobby&ack=all');
    expect(apAlertsLink(APS[2])).toBe('/monitoring/alerts?subject_kind=ap&subject_ref=3&about=mr-cafe&ack=all');
    expect(parseApId('12')).toBe(12);
    expect(parseApId('0')).toBeNull();
    expect(parseApId('x1')).toBeNull();
    expect(parseApId(null)).toBeNull();
    expect(parseApState('down')).toBe('down');
    expect(parseApState('bogus')).toBeNull();
    expect(parseApState('')).toBeNull();
  });

  it('tones utilization against the threshold', () => {
    expect(utilizationTone(null, 80)).toBe('neutral');
    expect(utilizationTone(85, 80)).toBe('danger');
    expect(utilizationTone(65, 80)).toBe('warning');
    expect(utilizationTone(20, 80)).toBe('success');
  });

  it('builds the history series', () => {
    const samples: AccessPointSample[] = [
      {
        sampled_at: '2026-11-30T10:00:00Z',
        clients: 5,
        radios: [
          { slot: '0', band: '2.4 GHz', channel: 6, utilization: 30, clients: 2 },
          { slot: '1', band: '5 GHz', channel: 36, utilization: 50, clients: 3 },
          { slot: '2', band: '5 GHz', channel: 100, utilization: 10, clients: 0 },
        ],
      },
      { sampled_at: '2026-11-30T10:15:00Z', clients: null, radios: [] },
      {
        sampled_at: '2026-11-30T10:30:00Z',
        clients: 8,
        radios: [{ slot: '1', band: '5 GHz', channel: 36, utilization: 70, clients: 8 }],
      },
    ];
    expect(clientPoints(samples)).toEqual([
      { time: '2026-11-30T10:00:00Z', value: 5 },
      { time: '2026-11-30T10:30:00Z', value: 8 },
    ]);
    const series = utilizationSeries(samples);
    expect(series.map((s) => s.name)).toEqual(['2.4 GHz', '5 GHz (radio 1)', '5 GHz (radio 2)']);
    expect(series[1].data.map((p) => p.value)).toEqual([50, 70]);
  });
});
