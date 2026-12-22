import { describe, expect, it } from 'vitest';

import { statusTone } from '@/lib/severity';

import {
  formatLossPct,
  formatMs,
  intInRange,
  numberText,
  optionalPositive,
  parseServiceDays,
  sortByStatus,
  statusSortRank,
  subjectAlertsLink,
} from './serviceMonitoring';

describe('status sorting', () => {
  it('ranks every status of the three lists worst first', () => {
    expect(statusSortRank('down')).toBe(0);
    expect(statusSortRank('unreached')).toBe(0);
    expect(statusSortRank('error')).toBe(0);
    expect(statusSortRank('degraded')).toBe(1);
    expect(statusSortRank('unknown')).toBe(2);
    expect(statusSortRank('up')).toBe(3);
    expect(statusSortRank('reached')).toBe(3);
  });

  it('colours a path test status like the other statuses', () => {
    expect(statusTone('reached')).toBe('success');
    expect(statusTone('unreached')).toBe('danger');
  });

  it('sorts down and degraded first, then by name, without changing the input', () => {
    const items = [
      { name: 'b-up', status: 'up' },
      { name: 'a-up', status: 'up' },
      { name: 'unknown', status: 'unknown' },
      { name: 'degraded', status: 'degraded' },
      { name: 'down', status: 'down' },
    ];
    expect(sortByStatus(items).map((i) => i.name)).toEqual(['down', 'degraded', 'unknown', 'a-up', 'b-up']);
    expect(items[0].name).toBe('b-up');
  });
});

describe('formatting', () => {
  it('formats milliseconds and loss, with "-" when unknown', () => {
    expect(formatMs(12.44)).toBe('12.4 ms');
    expect(formatMs(null)).toBe('-');
    expect(formatLossPct(2.5)).toBe('2.5%');
    expect(formatLossPct(undefined)).toBe('-');
    expect(numberText(null)).toBe('');
    expect(numberText(30)).toBe('30');
  });
});

describe('number fields', () => {
  it('accepts whole numbers in range only', () => {
    expect(intInRange('60', 30, 86400, 'Interval')).toEqual({ value: 60, error: '' });
    expect(intInRange(' 30 ', 30, 86400, 'Interval').value).toBe(30);
    expect(intInRange('29', 30, 86400, 'Interval').error).toBe('Interval must be a whole number from 30 to 86400');
    expect(intInRange('1.5', 1, 10, 'Count').value).toBeNull();
    expect(intInRange('', 1, 10, 'Count').value).toBeNull();
  });

  it('reads an optional positive number', () => {
    expect(optionalPositive('', 'Latency')).toEqual({ value: null, error: '' });
    expect(optionalPositive('250', 'Latency')).toEqual({ value: 250, error: '' });
    expect(optionalPositive('0', 'Latency').error).toBe('Latency must be a number above 0, or empty');
    expect(optionalPositive('abc', 'Latency').error).not.toBe('');
  });
});

describe('subjectAlertsLink and parseServiceDays', () => {
  it('opens the one Alerts list filtered to a probe, path test or service by its id', () => {
    expect(subjectAlertsLink('probe', 4, 'Portal health')).toBe(
      '/monitoring/alerts?subject_kind=probe&subject_ref=4&about=Portal+health&ack=all',
    );
    expect(subjectAlertsLink('path_test', 9, 'To edge')).toBe(
      '/monitoring/alerts?subject_kind=path_test&subject_ref=9&about=To+edge&ack=all',
    );
    expect(subjectAlertsLink('service', 2)).toBe('/monitoring/alerts?subject_kind=service&subject_ref=2&ack=all');
  });

  it('takes only a listed window', () => {
    expect(parseServiceDays('90')).toBe(90);
    expect(parseServiceDays('12')).toBeNull();
    expect(parseServiceDays(null)).toBeNull();
    expect(parseServiceDays('')).toBeNull();
  });
});
