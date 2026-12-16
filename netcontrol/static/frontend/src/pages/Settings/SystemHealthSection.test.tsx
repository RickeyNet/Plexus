// Settings > System > System health: the poll loop line and its behind
// warning, the recent sweeps, the background jobs, the receivers' drops and
// the delivery queues. The API hook is mocked.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { SystemHealth } from '@/api/systemHealth';
import { alertSubjectName } from '@/lib/healthReason';
import { SYSTEM_HEALTH_PATH, alertSubjectLink } from '@/pages/Monitoring/helpers';

import { SystemHealthSection } from './SystemHealthSection';
import { formatSeconds, pollLoopSummary, receiverDropped } from './systemHealth';

const state = vi.hoisted(() => ({ data: undefined as SystemHealth | undefined }));
vi.mock('@/api/systemHealth', () => ({ useSystemHealth: () => ({ data: state.data }) }));

const NOW = Date.parse('2026-06-01T12:00:00Z');

function health(overrides: Partial<SystemHealth> = {}): SystemHealth {
  return {
    poll_loop: {
      enabled: true,
      interval_seconds: 300,
      behind_after_intervals: 3,
      last_sweep_finished_at: '2026-06-01T11:58:00+00:00',
      seconds_since_sweep: 120,
      behind: false,
      alert_id: null,
    },
    sweeps: [
      {
        id: 2, finished_at: '2026-06-01T11:58:00+00:00', duration_seconds: 4.2, manual: false,
        targets: 40, due: 38, polled: 35, failed: 3, backed_off: 1, late: 2, not_due: 2, remote: 5, alerts_created: 1,
      },
    ],
    loops: [
      {
        name: '_monitoring_poll_loop', task: 'running', died_with: '', reports_passes: false,
        last_finished_at: null, last_duration_seconds: null, last_failed_at: null, last_error: '', passes: 0, failures: 0,
      },
      {
        name: 'sla_rollup', task: 'unknown', died_with: '', reports_passes: true,
        last_finished_at: '2026-06-01T11:00:00+00:00', last_duration_seconds: 12, last_failed_at: '2026-06-01T10:00:00+00:00',
        last_error: 'TimeoutError', passes: 9, failures: 1,
      },
      {
        name: '_compliance_check_loop', task: 'died', died_with: 'RuntimeError', reports_passes: false,
        last_finished_at: null, last_duration_seconds: null, last_failed_at: null, last_error: '', passes: 0, failures: 0,
      },
    ],
    receivers: {
      syslog: { running: true, received: 100, errors: 0, dropped_source: 4, dropped_rate: 1 },
      trap: { running: false, received: 0, dropped_source: 0, dropped_rate: 0, dropped_community: 2, dropped_v3: 0, decode_dropped: 1, decode_backlog: 0 },
      events: { pending: 7, dropped: 0 },
      flow: { running: false, dropped_source: 0, dropped_rate: 0, dropped_queue: 0, dropped_buffer: 0, decode_queue: 0, buffered_records: 0 },
    },
    queues: [{ kind: 'notification', id: 'c1', name: 'NOC mail', depth: 3, size: 1000, dropped_queue_full: 0 }],
    ...overrides,
  };
}

function render(data: SystemHealth | undefined) {
  state.data = data;
  return renderToStaticMarkup(<MemoryRouter><SystemHealthSection /></MemoryRouter>);
}

describe('System health', () => {
  it('shows the sweeps, the jobs, the receivers and the queues', () => {
    const html = render(health());
    expect(html).toContain('Recent sweeps');
    expect(html).toContain('Scheduled');
    expect(html).toContain('4.2 s');
    expect(html).toContain('_compliance_check_loop');
    expect(html).toContain('Died');
    expect(html).toContain('RuntimeError');
    expect(html).toContain('Other process');
    expect(html).toContain('9 ok, 1 failed');
    expect(html).toContain('TimeoutError');
    expect(html).toContain('NOC mail');
    expect(html).toContain('3 of 1000');
    expect(html).not.toContain('The poll loop is behind');
  });

  it('warns when the poll loop is behind and links its alert', () => {
    const data = health();
    data.poll_loop = { ...data.poll_loop, behind: true, alert_id: 42 };
    const html = render(data);
    expect(html).toContain('The poll loop is behind');
    expect(html).toContain('No monitoring sweep finished in 3 poll intervals');
    expect(html).toContain('href="/monitoring/alerts/42"');
  });

  it('says when nothing is stored or running yet', () => {
    const html = render(health({ sweeps: [], queues: [] }));
    expect(html).toContain('No sweep stored yet.');
    expect(html).toContain('No notification channel, SIEM sink or event webhook is running.');
  });
});

describe('System health helpers', () => {
  it('summarises the poll loop', () => {
    const loop = health().poll_loop;
    expect(pollLoopSummary(loop, NOW)).toBe('Last sweep finished 2m ago (every 5m 0s).');
    expect(pollLoopSummary({ ...loop, last_sweep_finished_at: null }, NOW)).toBe('No sweep finished yet (every 5m 0s).');
    expect(pollLoopSummary({ ...loop, enabled: false }, NOW)).toBe('Polling is off.');
  });

  it('formats durations and sums the drops of every reason', () => {
    expect(formatSeconds(null)).toBe('-');
    expect(formatSeconds(0.42)).toBe('0.4 s');
    expect(formatSeconds(42)).toBe('42 s');
    expect(formatSeconds(185)).toBe('3m 5s');
    expect(receiverDropped(health().receivers.syslog)).toBe(5);
    expect(receiverDropped(health().receivers.trap)).toBe(3);
    expect(receiverDropped(undefined)).toBe(0);
  });

  it('names an alert about Plexus itself and opens System health from it', () => {
    expect(alertSubjectName({ host_id: null, subject_kind: 'system', subject_name: 'poll loop' })).toBe('Plexus poll loop');
    expect(alertSubjectLink({ host_id: null, subject_kind: 'system', subject_ref: 'poll_loop' })).toBe(SYSTEM_HEALTH_PATH);
  });
});
