import { describe, expect, it } from 'vitest';

import { artifactTypeLabel, columnLabel, partialPeriodNote, reportTypeLabel } from './helpers';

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
