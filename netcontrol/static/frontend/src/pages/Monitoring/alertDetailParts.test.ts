// The alert page's worked-out parts: which stored series charts an alert's
// value, over what range, and the alert's own timeline. Invented data.
import { describe, expect, it } from 'vitest';

import type { AlertNotification, MonitoringAlert } from '@/api/monitoring';

import { alertChartRange, alertCompareTo, alertSampleMetric, alertTimeline, alertValueSeries } from './alertDetailParts';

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

  it('charts the measured metric of a baseline deviation alert', () => {
    expect(alertSampleMetric({ host_id: 7, metric: 'baseline_cpu_percent' })).toBe('cpu_percent');
    expect(alertSampleMetric({ host_id: 7, metric: 'baseline_response_time_ms' })).toBe('response_time_ms');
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
        notice({ event: 'escalated', sent_at: '2026-01-02 03:20:00' }),
        notice({ event: 'escalated', channel_name: 'On-call', channel_type: 'pagerduty', ok: 0, error: 'HTTP 503', sent_at: '2026-01-02 03:20:00' }),
        notice({ event: 'resolved', sent_at: '2026-01-02 04:00:01' }),
      ],
    );
    expect(entries.map((e) => [e.kind, e.text])).toEqual([
      ['raised', 'Raised (critical)'],
      ['notified', 'Notified on NOC email (email)'],
      ['notify_failed', 'Notice not delivered on On-call (pagerduty) after 4 attempts: HTTP 503'],
      ['notified', 'Escalation notice sent on NOC email (email)'],
      ['notify_failed', 'Escalation notice not delivered on On-call (pagerduty) after 1 attempt: HTTP 503'],
      ['acknowledged', 'Acknowledged by operator'],
      ['cleared', 'Cleared: its source saw the condition gone'],
      ['recovery', 'Recovery notice sent on NOC email (email)'],
    ]);
  });

  it('adds each escalation policy step and its notices', () => {
    const step = {
      policy_id: 1,
      policy_name: 'Network',
      cycle: 0,
      step: 0,
      channel_ids: ['c1'],
      rotation_name: '',
      oncall_name: '',
      note: '',
      fired_at: '2026-01-02 03:10:00',
    };
    const entries = alertTimeline(
      ALERT,
      [notice({ event: 'policy_step', sent_at: '2026-01-02 03:10:01' })],
      [
        step,
        { ...step, cycle: 1, step: 1, rotation_name: 'Network on call', oncall_name: 'Sam', fired_at: '2026-01-02 03:50:00' },
        { ...step, step: 1, note: 'its on-call rotation has no members', channel_ids: [], fired_at: '2026-01-02 03:20:00' },
      ],
    );
    expect(entries.map((e) => [e.kind, e.text])).toEqual([
      ['raised', 'Raised (critical)'],
      ['policy_step', 'Escalation policy Network, step 1'],
      ['notified', 'Escalation step notice sent on NOC email (email)'],
      ['policy_step', 'Escalation policy Network, step 2; its on-call rotation has no members'],
      ['policy_step', 'Escalation policy Network, step 2 (repeat 1): on call Sam (Network on call)'],
    ]);
  });

  it('says a notice was dropped, not tried, when the channel never sent it', () => {
    const entries = alertTimeline(ALERT, [
      notice({ channel_name: 'Pager hook', channel_type: 'webhook', ok: 0, attempts: 0, error: "Dropped: the channel's queue was full" }),
      notice({ event: 'resolved', channel_name: 'Old hook', channel_type: '', ok: 0, attempts: 0, error: 'Dropped: the channel was removed' }),
    ]);
    expect(entries.map((e) => [e.kind, e.text])).toEqual([
      ['raised', 'Raised (critical)'],
      ['notify_failed', "Notice dropped on Pager hook (webhook): the channel's queue was full"],
      ['notify_failed', 'Recovery notice dropped on Old hook: the channel was removed'],
    ]);
  });

  it('notes a notice that went in a rate-limit digest', () => {
    const entries = alertTimeline(ALERT, [notice({ error: 'In a digest of 12 notices' })]);
    expect(entries.map((e) => [e.kind, e.text])).toEqual([
      ['raised', 'Raised (critical)'],
      ['notified', 'Notified on NOC email (email) (in a digest of 12 notices)'],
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

describe('alertTimeline closed by Plexus', () => {
  it.each([
    ['auto-resolved (expired)', 'Closed by Plexus: it expired'],
    ['auto-resolved (not monitored)', 'Closed by Plexus: a rule marks it as not monitored'],
    ['auto-resolved (port not counted)', 'Closed by Plexus: the port is not a link between network devices'],
    ['auto-resolved (source no longer polled)', 'Closed by Plexus: its source is no longer polled'],
  ])('words %s as a Plexus close, not the source clearing it', (resolved_by, text) => {
    const timeline = alertTimeline({
      state: 'resolved',
      resolved_by,
      created_at: '2026-01-01 00:00:00',
      cleared_at: '2026-01-02 00:00:00',
    } as MonitoringAlert);
    expect(timeline.find((e) => e.kind === 'cleared')?.text).toBe(text);
  });
});

describe('alertCompareTo', () => {
  it('opens the comparison on the sample an alert is measured by', () => {
    expect(alertCompareTo({ host_id: 7, metric: 'cpu' })).toBe('/metric-compare?s=m:7:cpu_percent');
    expect(alertCompareTo({ host_id: 7, metric: 'response_time' })).toBe('/metric-compare?s=m:7:response_time_ms');
    expect(alertCompareTo({ host_id: 7, metric: 'host_down' })).toBe('/metric-compare?s=m:7:packet_loss_pct');
  });

  it('falls back to CPU and memory for a metric the page does not offer, and has no link without a device', () => {
    expect(alertCompareTo({ host_id: 7, metric: 'interface_down' })).toBe('/metric-compare?s=m:7:cpu_percent&s=m:7:memory_percent');
    expect(alertCompareTo({ host_id: null, metric: 'cpu' })).toBeNull();
  });
});
