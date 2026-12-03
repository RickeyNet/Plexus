import { describe, expect, it } from 'vitest';

import { ApiError } from '@/api/client';
import type { MerakiBulkScanResult, RunScanBulkResult } from '@/api/compliance';

import {
  findingOutcome,
  hostScanOutcome,
  merakiBulkScanOutcome,
  merakiBulkScanRunning,
  reasonSentence,
  scanErrorSummary,
  scanPercent,
  scanPollProblem,
} from './scanHelpers';

const result = (partial: Partial<RunScanBulkResult>): RunScanBulkResult => ({
  hosts_scanned: 0,
  violations: 0,
  errors: 0,
  results: [],
  ...partial,
});

describe('scanPercent', () => {
  it('is null until the total is known', () => {
    expect(scanPercent(0, 0)).toBeNull();
    expect(scanPercent(undefined, null)).toBeNull();
  });

  it('rounds the share of hosts done', () => {
    expect(scanPercent(1, 3)).toBe(33);
    expect(scanPercent(4, 4)).toBe(100);
  });
});

describe('hostScanOutcome', () => {
  it('reports a failed job with its error', () => {
    expect(hostScanOutcome({ status: 'failed', result: null, error: 'credential not found' })).toEqual({
      tone: 'danger',
      message: 'Scan failed: credential not found',
    });
  });

  it('counts non-compliant hosts and errors', () => {
    const out = hostScanOutcome({
      status: 'completed',
      result: result({ hosts_scanned: 5, violations: 2, errors: 1 }),
      error: null,
    });
    expect(out.tone).toBe('warning');
    expect(out.message).toBe('5 host(s) scanned, 2 non-compliant, 1 error(s).');
  });

  it('reports errors without violations as danger', () => {
    const out = hostScanOutcome({ status: 'completed', result: result({ hosts_scanned: 3, errors: 3 }), error: null });
    expect(out).toEqual({ tone: 'danger', message: '3 host(s) scanned, 3 error(s).' });
  });

  it('says why the hosts errored', () => {
    const row = (hostname: string, status: string, error: string | null = null) => ({
      host_id: 1,
      hostname,
      status,
      passed_rules: 0,
      failed_rules: 0,
      total_rules: 0,
      result_id: null,
      error,
    });
    const same = hostScanOutcome({
      status: 'completed',
      result: result({
        hosts_scanned: 2,
        errors: 2,
        results: [row('a', 'error', 'Authentication failed'), row('b', 'error', 'Authentication failed')],
      }),
      error: null,
    });
    expect(same.message).toBe('2 host(s) scanned, 2 error(s). Reason: Authentication failed.');
    const mixed = hostScanOutcome({
      status: 'partial',
      result: result({
        hosts_scanned: 4,
        violations: 1,
        errors: 3,
        results: [
          row('a', 'error', 'Timed out'),
          row('b', 'error', 'Authentication failed'),
          row('c', 'non-compliant'),
          row('d', 'error', 'Authentication failed'),
        ],
      }),
      error: 'Stopped early.',
    });
    expect(mixed.message).toBe(
      '4 host(s) scanned, 1 non-compliant, 3 error(s). Most common reason (2 of 3): Authentication failed. Stopped early.',
    );
  });

  it('reports an all-compliant scan', () => {
    const out = hostScanOutcome({ status: 'completed', result: result({ hosts_scanned: 4 }), error: null });
    expect(out).toEqual({ tone: 'success', message: '4 host(s) scanned - all compliant.' });
  });

  it('warns on an empty or partial scan', () => {
    expect(hostScanOutcome({ status: 'completed', result: result({}), error: null }).tone).toBe('warning');
    const partial = hostScanOutcome({
      status: 'partial',
      result: result({ hosts_scanned: 2 }),
      error: 'Stopped after 2 of 3 hosts.',
    });
    expect(partial.tone).toBe('warning');
    expect(partial.message).toBe('2 host(s) scanned - all compliant. Stopped after 2 of 3 hosts.');
  });
});

describe('scanErrorSummary', () => {
  it('is empty when no errored host gives a reason', () => {
    expect(scanErrorSummary([])).toBe('');
    expect(scanErrorSummary([{ status: 'error' }, { status: 'error', error: '  ' }])).toBe('');
    expect(scanErrorSummary([{ status: 'compliant', error: 'ignored' }])).toBe('');
  });

  it('keeps the first reason seen on a tie', () => {
    expect(
      scanErrorSummary([
        { status: 'error', error: 'Timed out' },
        { status: 'error', error: 'Refused' },
      ]),
    ).toBe(' Most common reason (1 of 2): Timed out.');
  });
});

describe('reasonSentence', () => {
  it('keeps the first line and ends it once', () => {
    expect(reasonSentence('Login failed\nCommon causes: wrong password')).toBe('Login failed.');
    expect(reasonSentence('Login failed.')).toBe('Login failed.');
    expect(reasonSentence(null)).toBe('');
  });

  it('clips a long reason', () => {
    const out = reasonSentence('x'.repeat(500));
    expect(out).toHaveLength(201);
    expect(out.endsWith('…')).toBe(true);
  });
});

describe('findingOutcome', () => {
  it('maps pass, fail and unreadable', () => {
    expect(findingOutcome({ passed: true })).toEqual({ label: 'PASS', tone: 'success' });
    expect(findingOutcome({ passed: false })).toEqual({ label: 'FAIL', tone: 'danger' });
    expect(findingOutcome({ passed: null, unreadable: true })).toEqual({ label: 'UNREADABLE', tone: 'warning' });
  });
});

const bulk = (partial: Partial<MerakiBulkScanResult>): MerakiBulkScanResult => ({
  bulk: true,
  assignments_total: 4,
  assignments_scanned: 4,
  assignments_failed: 0,
  orgs_total: 2,
  targets: 30,
  non_compliant: 0,
  errors: 0,
  collection_warnings: 0,
  results: [],
  skipped: [],
  ...partial,
});

const skip = {
  assignment_id: 9,
  org_ref: 1,
  org_name: 'Example Org',
  profile_id: 2,
  profile_name: 'Switch Baseline',
  reason: 'already being scanned',
};

describe('merakiBulkScanRunning', () => {
  it('counts assignments and names the organizations being collected', () => {
    expect(
      merakiBulkScanRunning({
        bulk: true,
        assignments_total: 12,
        assignments_done: 3,
        orgs_total: 3,
        orgs_done: 1,
        non_compliant: 2,
        errors: 1,
        failed: 0,
        running_orgs: ['Org A', 'Org B'],
      }),
    ).toEqual({
      headline: 'Scanning 3 of 12 assignments…',
      detail: 'Collecting Org A, Org B · 1 of 3 organizations done · 2 non-compliant, 1 unreadable so far',
    });
  });

  it('shows the API calls of the collections under way', () => {
    expect(
      merakiBulkScanRunning({ assignments_total: 2, running_orgs: ['Org A'], calls_done: 40, calls_total: 310 })
        .detail,
    ).toBe('Collecting Org A · 40 of 310 API calls · 0 non-compliant, 0 unreadable so far');
  });

  it('says it is starting before the first progress arrives', () => {
    expect(merakiBulkScanRunning(undefined).headline).toBe('Starting scan…');
  });
});

describe('merakiBulkScanOutcome', () => {
  it('is a success when every assignment is compliant', () => {
    expect(merakiBulkScanOutcome({ status: 'completed', error: null, result: bulk({}) })).toEqual({
      tone: 'success',
      message: '4 of 4 assignments scanned, 30 targets checked, 0 non-compliant, 0 unreadable.',
    });
  });

  it('warns on non-compliant targets and lists skipped assignments', () => {
    expect(
      merakiBulkScanOutcome({ status: 'completed', error: null, result: bulk({ non_compliant: 5, skipped: [skip] }) }),
    ).toEqual({
      tone: 'warning',
      message: '4 of 4 assignments scanned, 30 targets checked, 5 non-compliant, 0 unreadable, 1 skipped.',
    });
  });

  it('is danger on unreadable targets without findings, warning on collection warnings alone', () => {
    const unreadable = merakiBulkScanOutcome({ status: 'completed', error: null, result: bulk({ errors: 2 }) });
    expect(unreadable.tone).toBe('danger');
    const warned = merakiBulkScanOutcome({
      status: 'partial',
      error: null,
      result: bulk({ collection_warnings: 1 }),
    });
    expect(warned.tone).toBe('warning');
    expect(warned.message).toContain('1 collection warning');
  });

  it('is danger when an assignment failed, even with findings', () => {
    const out = merakiBulkScanOutcome({
      status: 'partial',
      error: null,
      result: bulk({ assignments_scanned: 3, assignments_failed: 1, non_compliant: 2 }),
    });
    expect(out.tone).toBe('danger');
    expect(out.message).toContain('1 failed');
  });

  it('reports a failed job with its error', () => {
    expect(merakiBulkScanOutcome({ status: 'failed', error: 'no API key', result: null })).toEqual({
      tone: 'danger',
      message: 'Scan failed: no API key',
    });
    const withRows = merakiBulkScanOutcome({
      status: 'failed',
      error: 'all assignments failed',
      result: bulk({ assignments_scanned: 0, assignments_failed: 4, targets: 0 }),
    });
    expect(withRows.tone).toBe('danger');
    expect(withRows.message.startsWith('Scan failed: all assignments failed. 0 of 4')).toBe(true);
  });
});

describe('scanPollProblem', () => {
  it('says the job record expired on a 404', () => {
    const out = scanPollProblem(new ApiError(404, null, '404 Scan job not found'));
    expect(out.final).toBe(true);
    expect(out.message).toContain('may have expired');
  });

  it('names another refusal instead of calling it expired', () => {
    const out = scanPollProblem(new ApiError(403, null, '403 Forbidden'));
    expect(out.final).toBe(true);
    expect(out.message).toContain('403 Forbidden');
    expect(out.message).not.toContain('expired');
  });

  it('says the scan keeps running when the server could not be reached', () => {
    for (const error of [new TypeError('Failed to fetch'), new ApiError(504, null, '504 Gateway Timeout')]) {
      const out = scanPollProblem(error);
      expect(out.final).toBe(false);
      expect(out.message).toContain('keeps running');
    }
  });
});
