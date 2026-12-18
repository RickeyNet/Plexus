import { describe, expect, it } from 'vitest';

import { formatChangeTime, formatLoss, formatResponseTime, formatSpeed, formatUtilization, parseTopCount, parseTopPeriod } from './topList';

describe('top list address values', () => {
  it('keeps an offered count and falls back to 10 for anything else', () => {
    expect(parseTopCount('50')).toBe(50);
    expect(parseTopCount('5')).toBe(5);
    expect(parseTopCount('7')).toBe(10);
    expect(parseTopCount('abc')).toBe(10);
    expect(parseTopCount(null)).toBe(10);
  });
  it('keeps a known period and falls back to 6h', () => {
    expect(parseTopPeriod('24h')).toBe('24h');
    expect(parseTopPeriod('7d')).toBe('6h');
    expect(parseTopPeriod(undefined)).toBe('6h');
  });
});

describe('top list figures', () => {
  it('formats utilization to one decimal', () => {
    expect(formatUtilization(42.46)).toBe('42.5%');
    expect(formatUtilization(0)).toBe('0.0%');
    expect(formatUtilization(0.01)).toBe('<0.1%');
  });
  it('formats link speed', () => {
    expect(formatSpeed(1000)).toBe('1 Gbps');
    expect(formatSpeed(10000)).toBe('10 Gbps');
    expect(formatSpeed(100)).toBe('100 Mbps');
    expect(formatSpeed(0)).toBe('-');
    expect(formatSpeed(null)).toBe('-');
  });
});

describe('change time format', () => {
  it('reads a stored UTC time and falls back to the text or a dash', () => {
    expect(formatChangeTime('2026-12-18 03:20:37')).toBe(new Date(Date.UTC(2026, 11, 18, 3, 20, 37)).toLocaleString());
    expect(formatChangeTime('not a time')).toBe('not a time');
    expect(formatChangeTime(null)).toBe('-');
  });
});

describe('loss and response time formats', () => {
  it('shows loss with one decimal and a floor for a trace', () => {
    expect(formatLoss(12.54)).toBe('12.5%');
    expect(formatLoss(100)).toBe('100.0%');
    expect(formatLoss(0.01)).toBe('<0.1%');
  });
  it('shows milliseconds, seconds from 1000 ms and a floor under one', () => {
    expect(formatResponseTime(42.4)).toBe('42 ms');
    expect(formatResponseTime(0.4)).toBe('<1 ms');
    expect(formatResponseTime(0)).toBe('0 ms');
    expect(formatResponseTime(1500)).toBe('1.5 s');
  });
});
