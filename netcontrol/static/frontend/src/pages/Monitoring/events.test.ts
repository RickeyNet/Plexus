import { describe, expect, it } from 'vitest';

import type { EventVolume } from '@/api/monitoring';

import {
  applySavedSearchChanges,
  EVENT_TYPES,
  eventRangeFilter,
  matchingSavedSearch,
  parseEventLocalTime,
  parseEventRange,
  savedSearchFilters,
  volumeSenderLabel,
  volumeSeries,
  volumeTotals,
  stopActivationKey,
  eventAlertText,
  eventHostLabel,
  eventRowKey,
  eventsLink,
  matchActionText,
  parseEventId,
  parseEventSeverity,
  parseEventType,
  senderInInventory,
  trapName,
} from './events';

describe('eventRowKey', () => {
  it('keys a row by its stored id wherever it sits in the list', () => {
    const e = { id: 42, received_at: '2026-01-01 00:00:00', source_ip: '192.0.2.1' };
    expect(eventRowKey(e, 0)).toBe(eventRowKey(e, 7));
    expect(eventRowKey({ id: 43 }, 0)).not.toBe(eventRowKey(e, 0));
  });

  it('falls back to the position for a row without an id', () => {
    expect(eventRowKey({ source_ip: '192.0.2.1' }, 3)).toBe('at:3');
    // An id never collides with a position key.
    expect(eventRowKey({ id: 3 }, 0)).not.toBe(eventRowKey({}, 3));
  });
});

describe('event type filter', () => {
  it('sends the stored event_type values', () => {
    // The receiver stores traps with event_type "trap": "snmp_trap" matched nothing.
    expect(EVENT_TYPES.map((t) => t.value)).toEqual(['syslog', 'trap']);
    expect(EVENT_TYPES.find((t) => t.value === 'trap')?.label).toBe('SNMP Trap');
  });
});

describe('eventHostLabel', () => {
  it('prefers the hostname, then the host id, then the source address', () => {
    expect(eventHostLabel({ hostname: 'core-sw1', host_id: 3, source_ip: '192.0.2.1' })).toBe('core-sw1');
    expect(eventHostLabel({ host_id: 3, source_ip: '192.0.2.1' })).toBe('3');
    expect(eventHostLabel({ source_ip: '203.0.113.9' })).toBe('203.0.113.9');
    expect(eventHostLabel({})).toBe('-');
  });
});

describe('trapName', () => {
  it('reads the trap name of a named trap message', () => {
    expect(trapName('linkDown: ifIndex 12, ifAdminStatus up, ifOperStatus down')).toBe('linkDown');
    expect(trapName('coldStart: Agent started: the device reloaded or powered on')).toBe('coldStart');
  });

  it('is empty for an unknown or undecoded trap', () => {
    expect(trapName('SNMP trap 1.3.6.1.4.1.99999.0.1: 1.3.6.1.4.1.99999.1.0 = x')).toBe('');
    expect(trapName('SNMP trap from 192.0.2.5 (120 bytes)')).toBe('');
    expect(trapName('')).toBe('');
    expect(trapName(undefined)).toBe('');
  });
});

describe('the Events URL', () => {
  it('reads an event id and the filters, ignoring what it does not know', () => {
    expect(parseEventId('41')).toBe(41);
    expect(parseEventId('0')).toBeNull();
    expect(parseEventId('4x')).toBeNull();
    expect(parseEventId(null)).toBeNull();
    expect(parseEventType('trap')).toBe('trap');
    expect(parseEventType('snmp_trap')).toBeNull();
    expect(parseEventSeverity('error')).toBe('error');
    expect(parseEventSeverity('')).toBeNull();
    expect(parseEventSeverity('bad')).toBeNull();
  });

  it('links to a sender\'s messages', () => {
    expect(eventsLink()).toBe('/monitoring/events');
    expect(eventsLink({ q: '198.51.100.9' })).toBe('/monitoring/events?q=198.51.100.9');
    expect(eventsLink({ type: 'trap', q: 'x' })).toBe('/monitoring/events?type=trap&q=x');
    expect(eventsLink({ type: 'syslog' })).toBe('/monitoring/events');
  });
});

describe('event rows', () => {
  it('says whether the sender is in the inventory', () => {
    expect(senderInInventory({ in_inventory: false, host_id: 3 })).toBe(false);
    expect(senderInInventory({ host_id: 3 })).toBe(true);
    expect(senderInInventory({})).toBe(false);
  });

  it('names the alert and the rule, and what a rule does', () => {
    expect(eventAlertText({ id: 12, rule_name: 'Interface down' })).toBe('Alert #12: Interface down');
    expect(matchActionText('raise')).toBe('Raises');
    expect(matchActionText('clear')).toBe('Clears');
    expect(matchActionText('')).toBe('-');
  });
});

describe('stopActivationKey', () => {
  it('keeps Enter and Space off the row and lets Escape reach the dialog', () => {
    const stopped = (key: string) => {
      let stop = false;
      stopActivationKey({ key, stopPropagation: () => (stop = true) });
      return stop;
    };
    expect(stopped('Enter')).toBe(true);
    expect(stopped(' ')).toBe(true);
    expect(stopped('Escape')).toBe(false);
    expect(stopped('Tab')).toBe(false);
  });
});

describe('time range', () => {
  it('parses the range and a custom end from the URL', () => {
    expect(parseEventRange('24h')).toBe('24h');
    expect(parseEventRange('custom')).toBe('custom');
    expect(parseEventRange('2h')).toBeNull();
    expect(parseEventLocalTime('2026-12-01T08:00')).toBe('2026-12-01T08:00');
    expect(parseEventLocalTime('2026-12-01')).toBeNull();
    expect(parseEventLocalTime(null)).toBeNull();
  });

  it('sends a preset as hours and a custom window as UTC times', () => {
    expect(eventRangeFilter('7d', null, null)).toEqual({ lastHours: 168 });
    expect(eventRangeFilter(null, '2026-12-01T08:00', null)).toEqual({});
    expect(eventRangeFilter('custom', '2026-12-01T08:00', null)).toEqual({
      since: new Date('2026-12-01T08:00').toISOString(),
    });
  });
});

describe('saved searches', () => {
  it('keeps only the filters of the URL and restores them, clearing the rest', () => {
    const params = new URLSearchParams('type=trap&q=%20core%20&event=41&offset=100&severity=');
    expect(savedSearchFilters(params)).toEqual({ type: 'trap', q: 'core' });
    expect(applySavedSearchChanges({ severity: 'error' })).toEqual({
      offset: null,
      event: null,
      type: null,
      severity: 'error',
      q: null,
      range: null,
      since: null,
      until: null,
    });
  });

  it('finds the saved search the current filters match', () => {
    const searches: { id: number; filters: Record<string, string> }[] = [
      { id: 1, filters: { severity: 'error' } },
      { id: 2, filters: { severity: 'error', q: 'core' } },
    ];
    expect(matchingSavedSearch(searches, { q: 'core', severity: 'error' })?.id).toBe(2);
    expect(matchingSavedSearch(searches, { severity: 'error' })?.id).toBe(1);
    expect(matchingSavedSearch(searches, {})).toBeUndefined();
  });
});

describe('volume chart', () => {
  const volume: EventVolume = {
    bucket: 'hour',
    since: '2026-12-01 08:30:00',
    until: '2026-12-01 10:15:00',
    retention_days: 30,
    buckets: [
      { start: '2026-12-01 10:00:00', severity: 'error', count: 3 },
      { start: '2026-12-01 10:00:00', severity: 'alert', count: 1 },
      { start: '2026-12-01 08:00:00', severity: 'critical', count: 2 },
      { start: '2026-12-01 08:00:00', severity: 'info', count: 4 },
    ],
    senders: [{ host_id: null, hostname: null, source_ip: '198.51.100.9', count: 10 }],
  };

  it('folds severities into groups and fills quiet buckets with zero', () => {
    const series = volumeSeries(volume);
    expect(series.map((s) => s.name)).toEqual(['Critical and above', 'Error', 'Notice and below']);
    expect(series[0].data).toEqual([
      { time: '2026-12-01 08:00:00', value: 2 },
      { time: '2026-12-01 09:00:00', value: 0 },
      { time: '2026-12-01 10:00:00', value: 1 },
    ]);
    expect(volumeSeries(undefined)).toEqual([]);
  });

  it('totals the groups and names a sender by host, else address', () => {
    expect(volumeTotals(volume)).toEqual([3, 3, 0, 4]);
    expect(volumeSenderLabel(volume.senders[0])).toBe('198.51.100.9');
    expect(volumeSenderLabel({ ...volume.senders[0], hostname: 'core-sw1' })).toBe('core-sw1');
  });
});
