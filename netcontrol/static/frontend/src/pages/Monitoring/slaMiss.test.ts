// Tests of the missed SLA target line: by how much, against which target,
// over which window, for a higher-is-better and a lower-is-better metric.
import { describe, expect, it } from 'vitest';

import { formatSlaValue, slaMissFromOutages, slaMisses, slaMissLine, type SlaEvaluation } from './slaMiss';

const UPTIME: SlaEvaluation = {
  target_name: 'Core uptime',
  metric: 'uptime',
  value: 99.12,
  target_value: 99.9,
  warning_value: 99,
  status: 'warn',
  window_days: 30,
};

describe('slaMissLine', () => {
  it('says how far below an uptime target the value is, and where the breach starts', () => {
    expect(slaMissLine(UPTIME)).toBe(
      'Uptime 99.120% is 0.780% below the target 99.900% of Core uptime over 30 days (warning; breach below 99.000%)',
    );
  });

  it('says how far above a latency target a breach is', () => {
    const row = { ...UPTIME, target_name: 'Gateway latency', metric: 'latency', value: 182.5, target_value: 50, warning_value: 100, status: 'breach' as const, window_days: 7 };
    expect(slaMissLine(row)).toBe(
      'Latency 182.50 ms is 132.50 ms above the target 50.00 ms of Gateway latency over 7 days (breach above 100.00 ms)',
    );
  });

  it('says nothing of a met target or one without a value', () => {
    expect(slaMissLine({ ...UPTIME, status: 'met', value: 99.95 })).toBeNull();
    expect(slaMissLine({ ...UPTIME, status: 'no_data', value: null })).toBeNull();
    expect(slaMissLine({ ...UPTIME, value: null })).toBeNull();
  });
});

describe('slaMisses', () => {
  it('keeps the missed rows, breaches first', () => {
    const breach = { ...UPTIME, target_name: 'Edge uptime', status: 'breach' as const, value: 97 };
    const met = { ...UPTIME, status: 'met' as const, value: 100 };
    expect(slaMisses([UPTIME, met, breach]).map((m) => m.row.target_name)).toEqual(['Edge uptime', 'Core uptime']);
  });
});

describe('slaMissFromOutages', () => {
  it('links the outages of an uptime target only', () => {
    expect(slaMissFromOutages({ metric: 'uptime' })).toBe(true);
    expect(slaMissFromOutages({ metric: 'packet_loss' })).toBe(false);
  });
});

describe('formatSlaValue', () => {
  it('prints the unit of the metric, and a dash for none', () => {
    expect(formatSlaValue('packet_loss', 1.5)).toBe('1.50%');
    expect(formatSlaValue('jitter', null)).toBe('-');
  });
});
