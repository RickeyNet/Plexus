import { describe, expect, it } from 'vitest';

import { ApiError } from './client';
import { hostExportUrl, merakiExportUrl, scanJobPollInterval, scanJobPollIsFinal } from './compliance';

describe('scanJobPollIsFinal', () => {
  it('is final when the job record is gone or the request is refused', () => {
    expect(scanJobPollIsFinal(new ApiError(404, null, '404 Scan job not found'))).toBe(true);
    expect(scanJobPollIsFinal(new ApiError(403, null, '403 Forbidden'))).toBe(true);
  });

  it('is transient for a network failure, a timeout, throttling and a server error', () => {
    expect(scanJobPollIsFinal(new TypeError('Failed to fetch'))).toBe(false);
    expect(scanJobPollIsFinal(new ApiError(408, null, '408 Request Timeout'))).toBe(false);
    expect(scanJobPollIsFinal(new ApiError(429, null, '429 Too Many Requests'))).toBe(false);
    expect(scanJobPollIsFinal(new ApiError(502, null, '502 Bad Gateway'))).toBe(false);
    expect(scanJobPollIsFinal(new ApiError(504, null, '504 Gateway Timeout'))).toBe(false);
  });
});

describe('scanJobPollInterval', () => {
  it('polls every 1.5 s until the first answer and while the job runs', () => {
    expect(scanJobPollInterval({ status: 'pending', data: undefined, error: null })).toBe(1500);
    expect(scanJobPollInterval({ status: 'success', data: { status: 'running' }, error: null })).toBe(1500);
  });

  it('stops once the job settled, even if a later poll failed', () => {
    expect(scanJobPollInterval({ status: 'success', data: { status: 'completed' }, error: null })).toBe(false);
    expect(
      scanJobPollInterval({
        status: 'error',
        data: { status: 'partial' },
        error: new ApiError(404, null, '404 Scan job not found'),
      }),
    ).toBe(false);
  });

  it('keeps polling, slower, after a transient failure of a running job', () => {
    expect(
      scanJobPollInterval({
        status: 'error',
        data: { status: 'running' },
        error: new ApiError(504, null, '504 Gateway Timeout'),
      }),
    ).toBe(5000);
    expect(scanJobPollInterval({ status: 'error', data: undefined, error: new TypeError('Failed to fetch') })).toBe(
      5000,
    );
  });

  it('stops when the job record is gone', () => {
    expect(
      scanJobPollInterval({
        status: 'error',
        data: { status: 'running' },
        error: new ApiError(404, null, '404 Scan job not found'),
      }),
    ).toBe(false);
  });
});

describe('hostExportUrl', () => {
  it('asks for a workbook of everything by default', () => {
    expect(hostExportUrl()).toBe('/api/compliance/export?format=xlsx');
  });

  it('carries the chosen profile, group and format', () => {
    expect(hostExportUrl({ format: 'csv', profileId: 4, groupId: 9, includePassed: true })).toBe(
      '/api/compliance/export?format=csv&profile_id=4&group_id=9&include_passed=true',
    );
    expect(hostExportUrl({ profileId: null, groupId: null, includePassed: false })).toBe(
      '/api/compliance/export?format=xlsx',
    );
  });
});

describe('merakiExportUrl', () => {
  it('asks for a workbook of everything by default', () => {
    expect(merakiExportUrl()).toBe('/api/compliance/meraki/export?format=xlsx');
  });

  it('carries the chosen organization, profile, topic and format', () => {
    expect(
      merakiExportUrl({ format: 'csv', orgRef: 3, profileId: 7, category: 'wireless', includePassed: true }),
    ).toBe('/api/compliance/meraki/export?format=csv&org_ref=3&profile_id=7&category=wireless&include_passed=true');
    expect(merakiExportUrl({ orgRef: null, profileId: null, category: '', includePassed: false })).toBe(
      '/api/compliance/meraki/export?format=xlsx',
    );
  });
});
