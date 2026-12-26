import { describe, expect, it } from 'vitest';

import type { MonitoringPoll } from '@/api/monitoring';

import {
  INHERIT_MODE,
  monitoredByLabel,
  monitoringModeOptions,
  monitoringModeToSend,
  parseMonitoringMode,
  showsPollMetrics,
  sourceStateBadge,
} from './monitoringMode';

const source = {
  provider: 'meraki',
  org_ref: 3,
  org_name: 'Example Org',
  device_id: 'd:Q2XX-0001',
  name: 'branch-ap-1',
  state: 'down' as const,
  raw_status: 'offline',
  state_since: '2026-11-30 10:00:00',
  last_collected_at: '2026-12-01 09:00:00',
  missing: false,
};

function row(extra: Partial<MonitoringPoll>): Partial<MonitoringPoll> {
  return { monitored_by: 'poll', effective_monitoring_mode: 'full', poller: null, source: null, ...extra };
}

describe('monitoredByLabel', () => {
  it('names every way a host is monitored', () => {
    expect(monitoredByLabel(row({}))).toBe('Poll');
    expect(monitoredByLabel(row({ monitored_by: 'ping', effective_monitoring_mode: 'ping' }))).toBe('Ping only');
    expect(monitoredByLabel(row({ monitored_by: 'off', effective_monitoring_mode: 'off' }))).toBe('Off');
    const poller = { id: 1, name: 'site-a', state: 'online' as const, last_seen_at: null };
    expect(monitoredByLabel(row({ monitored_by: 'remote', poller }))).toBe('Remote poller site-a');
    expect(monitoredByLabel(row({ monitored_by: 'remote', poller, effective_monitoring_mode: 'ping' }))).toBe(
      'Remote poller site-a (ping only)',
    );
    expect(monitoredByLabel(row({ monitored_by: 'source', source_linked: true, source }))).toBe(
      'Source: Meraki Example Org',
    );
    expect(monitoredByLabel(row({ monitored_by: 'source', source_linked: false }))).toBe('Source: no source link');
    expect(monitoredByLabel(row({ monitored_by: 'source', source_linked: true }))).toBe('Source: no state collected yet');
    // An older server sends no monitored_by: polled centrally.
    expect(monitoredByLabel({})).toBe('Poll');
  });
});

describe('sourceStateBadge', () => {
  it('shows the entity state of a source host only', () => {
    expect(sourceStateBadge({ monitored_by: 'source', source })).toEqual({ tone: 'danger', label: 'Down (source)' });
    expect(sourceStateBadge({ monitored_by: 'source', source: { ...source, state: 'degraded' } })?.tone).toBe('warning');
    expect(sourceStateBadge({ monitored_by: 'source', source: { ...source, state: 'unknown', missing: true } })?.label).toBe(
      'Not in last collection',
    );
    expect(sourceStateBadge({ monitored_by: 'poll', source })).toBeNull();
  });

  it('says Dormant for a dormant Meraki device, Down for an offline one', () => {
    const label = (raw_status: string, provider = 'meraki') =>
      sourceStateBadge({ monitored_by: 'source', source: { ...source, provider, raw_status, state: 'down' } })?.label;
    expect(label('dormant')).toBe('Dormant (source)');
    expect(label('offline')).toBe('Down (source)');
    expect(label('dormant', 'fmc')).toBe('Down (source)');
  });
});

describe('form helpers', () => {
  it('offers inherit on a host only', () => {
    expect(monitoringModeOptions('group').map((o) => o.value)).toEqual(['full', 'ping', 'source', 'off']);
    const host = monitoringModeOptions('host', 'source');
    expect(host[0]).toEqual({ value: INHERIT_MODE, label: 'Inherit from group (From topology source)' });
  });

  it('parses and sends only a change on an edit', () => {
    expect(parseMonitoringMode('')).toBeNull();
    expect(parseMonitoringMode('ping')).toBe('ping');
    expect(parseMonitoringMode('bogus')).toBeNull();
    expect(monitoringModeToSend(null, null, false)).toBeUndefined();
    expect(monitoringModeToSend(null, 'off', false)).toBe('off');
    expect(monitoringModeToSend('ping', 'ping', true)).toBeUndefined();
    expect(monitoringModeToSend('ping', null, true)).toBeNull();
    expect(monitoringModeToSend(undefined, 'source', true)).toBe('source');
  });

  it('hides poll metrics of hosts that are not polled', () => {
    expect(showsPollMetrics({ monitored_by: 'source' })).toBe(false);
    expect(showsPollMetrics({ monitored_by: 'off' })).toBe(false);
    expect(showsPollMetrics({ monitored_by: 'remote' })).toBe(true);
    expect(showsPollMetrics({})).toBe(true);
  });
});
