import { describe, expect, it } from 'vitest';

import type { ObjectChange } from '@/api/objectChanges';

import { mergeTimeline, parseTimelineKind } from './timeline';

// Invented rows in the shapes the four sources return, UTC times without a zone.
const SOURCES = {
  alerts: [{ id: 41, created_at: '2026-12-10 10:00:00', severity: 'critical', metric: 'cpu_percent', message: 'CPU 97% > 90%' }],
  syslog: [
    { timestamp: '2026-12-10 12:00:00', severity: 'error', message: '%LINK-3-UPDOWN: Interface Gi0/2, changed state to down' },
    { timestamp: '2026-12-10 08:00:00', severity: 'info', event_data: 'raw text' },
  ],
  changes: [
    {
      id: 3,
      object_type: 'host',
      object_id: '5',
      object_label: 'core-sw-01',
      action: 'update',
      user: 'admin',
      correlation_id: '',
      changed_at: '2026-12-10 11:00:00',
      changes: { ip_address: { before: '192.0.2.1', after: '192.0.2.10' } },
      before: null,
      after: null,
    } satisfies ObjectChange,
  ],
  transitions: [
    { id: 7, host_id: 5, entity_type: 'interface', entity_id: '2', old_state: 'up', new_state: 'down', transition_at: '2026-12-10 12:00:30' },
    { id: 6, host_id: 5, entity_type: 'host', entity_id: '', old_state: 'unknown', new_state: 'up', transition_at: '2026-12-09 09:00:00' },
  ],
  interfaceNames: new Map([['2', 'Gi0/2']]),
};

describe('mergeTimeline', () => {
  it('merges the four sources newest first', () => {
    const rows = mergeTimeline(SOURCES);
    expect(rows.map((r) => r.key)).toEqual(['state-7', 'syslog-0', 'change-3', 'alert-41', 'syslog-1', 'state-6']);
  });

  it('writes one line per entry', () => {
    const byKey = Object.fromEntries(mergeTimeline(SOURCES).map((r) => [r.key, r]));
    expect(byKey['alert-41']).toMatchObject({ kind: 'alert', severity: 'critical', text: 'CPU 97% > 90%', detail: 'cpu_percent · Open' });
    expect(byKey['alert-41'].alert?.id).toBe(41);
    expect(byKey['syslog-1'].text).toBe('raw text');
    expect(byKey['change-3']).toMatchObject({ kind: 'change', text: 'Update core-sw-01', detail: 'ip_address by admin' });
    expect(byKey['state-7']).toMatchObject({ kind: 'state', severity: 'down', text: 'Interface Gi0/2 down (was up)', interfaceName: 'Gi0/2' });
    expect(byKey['state-6'].text).toBe('Device up');
  });

  it('keeps one kind with the filter', () => {
    expect(mergeTimeline(SOURCES, 'alert').map((r) => r.key)).toEqual(['alert-41']);
    expect(mergeTimeline(SOURCES, 'state').map((r) => r.key)).toEqual(['state-7', 'state-6']);
    expect(mergeTimeline(SOURCES, 'syslog')).toHaveLength(2);
    expect(mergeTimeline(SOURCES, 'change')).toHaveLength(1);
  });

  it('names an interface it cannot name by its index, and sorts an entry without a time last', () => {
    const rows = mergeTimeline({
      transitions: [{ id: 1, host_id: 5, entity_type: 'interface', entity_id: '9', new_state: 'up', transition_at: null }],
      alerts: [{ id: 2, created_at: '2026-12-01 00:00:00', severity: 'warning' }],
    });
    expect(rows.map((r) => r.key)).toEqual(['alert-2', 'state-1']);
    expect(rows[1].text).toBe('Interface 9 up');
    expect(rows[1].interfaceName).toBeUndefined();
    expect(rows[0].text).toBe('Alert #2');
  });
});

describe('parseTimelineKind', () => {
  it('reads a kind from the URL, anything else is All', () => {
    expect(parseTimelineKind('alert')).toBe('alert');
    expect(parseTimelineKind('state')).toBe('state');
    expect(parseTimelineKind(null)).toBe('all');
    expect(parseTimelineKind('alerts')).toBe('all');
  });
});
