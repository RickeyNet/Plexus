// The alert page's worked-out parts: which stored series charts an alert's
// value, over what range, and the alert's own timeline. Invented data.
import { describe, expect, it } from 'vitest';

import type { AlertNotification, MonitoringAlert } from '@/api/monitoring';

import { alertChartRange, alertSampleMetric, alertTimeline, alertValueSeries } from './alertDetailParts';

const ALERT: MonitoringAlert = {
  id: 42,
  host_id: 7,
  metric: 'cpu',
  severity: 'critical',
  message: 'CPU high',
  acknowledged: false,
  created_at: '2026-01-02 03:04:05',
  last_seen_at: '2026-01-02 03:04:05',
  occurrence_count: 1,
};

function notice(over: Partial<AlertNotification>): AlertNotification {
  return {
    channel_id: 'c1',
    channel_name: 'NOC email',
    channel_type: 'email',
    event: 'raised',
    ok: 1,
    attempts: 1,
    error: '',
    sent_at: '2026-01-02 03:04:06',
    ...over,
  };
}

describe('alertSampleMetric', () => {
  it('maps a poll metric to its stored sample and keeps any other name', () => {
    expect(alertSampleMetric({ host_id: 7, metric: 'cpu' })).toBe('cpu_percent');
    expect(alertSampleMetric({ host_id: 7, metric: 'interface_down' })).toBe('if_down_count');
    expect(alertSampleMetric({ host_id: 7, metric: 'route_churn' })).toBe('route_count');
    expect(alertSampleMetric({ host_id: 7, metric: 'fan_down' })).toBe('fan_down');
    expect(alertSampleMetric({ host_id: 7, metric: 'host_down' })).toBe('packet_loss_pct');
  });

  it('has nothing to chart with no device', () => {
    expect(alertSampleMetric({ host_id: null, metric: 'probe_down' })).toBeNull();
    expect(alertSampleMetric({ host_id: 7, metric: '' })).toBeNull();
  });
});

describe('alertChartRange', () => {
  const now = Date.parse('2026-01-02T12:00:00Z');
  it('takes the shortest range from an hour before the alert until now', () => {
    expect(alertChartRange('2026-01-02 11:50:00', now)).toBe('6h');
    expect(alertChartRange('2026-01-02 11:30:00', now)).toBe('6h');
    expect(alertChartRange('2026-01-01 20:00:00', now)).toBe('24h');
    expect(alertChartRange('2025-12-30 12:00:00', now)).toBe('7d');
    expect(alertChartRange('2025-06-01 12:00:00', now)).toBe('30d');
    expect(alertChartRange(null, now)).toBe('24h');
  });
});

describe('alertValueSeries', () => {
  it('orders the samples oldest first and leaves out one with no value', () => {
    const [series] = alertValueSeries(
      [
        { sampled_at: '2026-01-02 03:10:00', val_avg: 90 },
        { sampled_at: '2026-01-02 03:00:00', value: 40 },
        { sampled_at: '2026-01-02 03:05:00', value: null },
      ],
      'cpu',
    );
    expect(series.name).toBe('cpu');
    expect(series.data).toEqual([
      { time: '2026-01-02 03:00:00', value: 40 },
      { time: '2026-01-02 03:10:00', value: 90 },
    ]);
    expect(alertValueSeries(undefined, 'cpu')[0].data).toEqual([]);
  });
});

describe('alertTimeline', () => {
  it('lists raised, each notice by channel, acknowledged and cleared in time order', () => {
    const entries = alertTimeline(
      {
        ...ALERT,
        acknowledged: true,
        acknowledged_by: 'operator',
        acknowledged_at: '2026-01-02 03:30:00',
        cleared_at: '2026-01-02 04:00:00',
      },
      [
        notice({}),
        notice({ channel_id: 'c2', channel_name: 'On-call', channel_type: 'pagerduty', ok: 0, attempts: 4, error: 'HTTP 503' }),
        notice({ event: 'resolved', sent_at: '2026-01-02 04:00:01' }),
      ],
    );
    expect(entries.map((e) => [e.kind, e.text])).toEqual([
      ['raised', 'Raised (critical)'],
      ['notified', 'Notified on NOC email (email)'],
      ['notify_failed', 'Notice not delivered on On-call (pagerduty) after 4 attempts: HTTP 503'],
      ['acknowledged', 'Acknowledged by operator'],
      ['cleared', 'Cleared: its source saw the condition gone'],
      ['recovery', 'Recovery notice sent on NOC email (email)'],
    ]);
  });

  it('tells a source resolving it from an operator acknowledging it, and adds escalation and repeats', () => {
    const entries = alertTimeline({
      ...ALERT,
      severity: 'critical',
      original_severity: 'warning',
      escalated: 1,
      escalated_at: '2026-01-02 03:20:00',
      occurrence_count: 3,
      last_seen_at: '2026-01-02 03:15:00',
      acknowledged: true,
      acknowledged_by: 'auto-resolved',
      acknowledged_at: '2026-01-02 03:40:00',
    });
    expect(entries.map((e) => e.text)).toEqual([
      'Raised (critical)',
      'Last seen (3 occurrences)',
      'Escalated to critical',
      'Cleared: its source resolved it',
    ]);
  });
});
