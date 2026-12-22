import { describe, expect, it } from 'vitest';

import {
  artifactTypeLabel,
  columnLabel,
  isScheduleOn,
  parseCircuitAmounts,
  parseDefinitionParams,
  partialPeriodNote,
  reportTypeLabel,
  scheduleLabel,
} from './helpers';

describe('parseCircuitAmounts', () => {
  it('reads the billing figures, zero included', () => {
    expect(parseCircuitAmounts({ commit: '100000000', burst: '0', cost: '2.5' })).toEqual({
      ok: true,
      values: { commit_rate_bps: 100_000_000, burst_limit_bps: 0, cost_per_mbps: 2.5 },
    });
  });

  it('names each field that is blank, not a number or negative instead of saving 0', () => {
    expect(parseCircuitAmounts({ commit: '', burst: '1e3x', cost: '-1' })).toEqual({
      ok: false,
      errors: {
        commit: 'Enter a commit rate of 0 or more',
        burst: 'Enter a burst limit of 0 or more',
        cost: 'Enter a cost of 0 or more',
      },
    });
    expect(parseCircuitAmounts({ commit: '10', burst: '20', cost: 'abc' })).toEqual({
      ok: false,
      errors: { cost: 'Enter a cost of 0 or more' },
    });
  });
});

describe('partialPeriodNote', () => {
  it('is empty for a period covered from its start', () => {
    expect(partialPeriodNote('')).toBe('');
    expect(partialPeriodNote(undefined)).toBe('');
    expect(partialPeriodNote(null)).toBe('');
  });

  it('says where the samples begin', () => {
    expect(partialPeriodNote('2026-03-04T06:00:00')).toBe(
      'Samples for this interface begin at 2026-03-04 06:00 UTC, after the period starts. '
        + 'The figures cover the period from there.',
    );
  });
});

describe('columnLabel', () => {
  it('turns a row key into a sentence-case header', () => {
    expect(columnLabel('hostname')).toBe('Hostname');
    expect(columnLabel('uptime_seconds')).toBe('Uptime seconds');
    expect(columnLabel('last_seen')).toBe('Last seen');
  });

  it('keeps the spelling of acronyms and units', () => {
    expect(columnLabel('ip_address')).toBe('IP address');
    expect(columnLabel('host_id')).toBe('Host ID');
    expect(columnLabel('avg_cpu_pct')).toBe('Avg CPU %');
    expect(columnLabel('in_bps')).toBe('In bps');
  });

  it('leaves an empty key alone', () => {
    expect(columnLabel('')).toBe('');
  });
});

describe('reportTypeLabel', () => {
  it('uses the names the Generate form shows', () => {
    expect(reportTypeLabel('interface')).toBe('Interface Utilization');
    expect(reportTypeLabel('network_documentation')).toBe('Network Documentation');
  });

  it('reads an unknown type as words and a missing one as "-"', () => {
    expect(reportTypeLabel('custom_export')).toBe('Custom export');
    expect(reportTypeLabel(undefined)).toBe('-');
  });
});

describe('artifactTypeLabel', () => {
  it('names known artifact types', () => {
    expect(artifactTypeLabel('svg')).toBe('SVG');
    expect(artifactTypeLabel('drawio')).toBe('draw.io');
  });

  it('upper-cases unknown types and names a missing one', () => {
    expect(artifactTypeLabel('xlsx')).toBe('XLSX');
    expect(artifactTypeLabel(undefined)).toBe('File');
  });
});

describe('schedule helpers', () => {
  it('reads off words and empty text as off', () => {
    for (const s of ['', ' ', 'off', 'Manual', 'disabled', undefined]) expect(isScheduleOn(s)).toBe(false);
    for (const s of ['@daily', '6h', 'every 2d']) expect(isScheduleOn(s)).toBe(true);
  });

  it('words a schedule', () => {
    expect(scheduleLabel('@weekly')).toBe('Every week');
    expect(scheduleLabel('6h')).toBe('Every 6h');
    expect(scheduleLabel('every 2d')).toBe('Every 2d');
    expect(scheduleLabel('off')).toBe('Off');
  });

  it('reads saved parameters, an empty object when they are not one', () => {
    expect(parseDefinitionParams('{"group_id": 4, "days": 7}')).toEqual({ group_id: 4, days: 7 });
    expect(parseDefinitionParams('[1]')).toEqual({});
    expect(parseDefinitionParams('nope')).toEqual({});
  });
});
