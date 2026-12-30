import { describe, expect, it } from 'vitest';

import type { Deployment, DeploymentCheckpoint } from '@/api/deployments';

import {
  canDelete,
  canExecute,
  canRollback,
  commandCount,
  filterDeployments,
  formatMetricValue,
  isApprovalBlocking,
  pendingRowAction,
  rowActionKey,
  verificationMetricRows,
} from './helpers';

const make = (over: Partial<Deployment>): Deployment =>
  ({ id: 1, status: 'planning', ...over }) as Deployment;

describe('action predicates', () => {
  it('canExecute is true only for planning or failed', () => {
    expect(canExecute('planning')).toBe(true);
    expect(canExecute('failed')).toBe(true);
    expect(canExecute('completed')).toBe(false);
    expect(canExecute('executing')).toBe(false);
  });

  it('isApprovalBlocking blocks gated deployments until approved', () => {
    expect(isApprovalBlocking(make({}))).toBe(false);
    expect(isApprovalBlocking(make({ requires_approval: 0 }))).toBe(false);
    expect(isApprovalBlocking(make({ requires_approval: 1 }))).toBe(true);
    expect(
      isApprovalBlocking(make({ requires_approval: true, approval_status: 'pending' })),
    ).toBe(true);
    expect(
      isApprovalBlocking(make({ requires_approval: 1, approval_status: 'rejected' })),
    ).toBe(true);
    expect(
      isApprovalBlocking(make({ requires_approval: 1, approval_status: 'approved' })),
    ).toBe(false);
  });

  it('canRollback covers terminal-success and verification states', () => {
    expect(canRollback('completed')).toBe(true);
    expect(canRollback('failed')).toBe(true);
    expect(canRollback('verified')).toBe(true);
    expect(canRollback('verification_failed')).toBe(true);
    expect(canRollback('planning')).toBe(false);
    expect(canRollback('executing')).toBe(false);
    // The server refuses these: wait for the verification, one rollback at a time.
    expect(canRollback('verifying')).toBe(false);
    expect(canRollback('rolling-back')).toBe(false);
    expect(canRollback('rolled-back')).toBe(false);
  });

  it('canDelete excludes in-flight states', () => {
    expect(canDelete('planning')).toBe(true);
    expect(canDelete('completed')).toBe(true);
    expect(canDelete('failed')).toBe(true);
    expect(canDelete('rolled-back')).toBe(true);
    expect(canDelete('executing')).toBe(false);
    expect(canDelete('rolling-back')).toBe(false);
  });
});

describe('commandCount', () => {
  it('counts non-blank lines and tolerates null', () => {
    expect(commandCount(null)).toBe(0);
    expect(commandCount('')).toBe(0);
    expect(commandCount('one')).toBe(1);
    expect(commandCount('one\ntwo\n\nthree\n   ')).toBe(3);
  });
});

describe('filterDeployments', () => {
  const items: Deployment[] = [
    make({ id: 1, status: 'planning', name: 'Core ACL update', group_name: 'Core' }),
    make({ id: 2, status: 'completed', name: 'Edge BGP tweak', group_name: 'Edge' }),
    make({ id: 3, status: 'planning', name: 'Lab cleanup', description: 'misc' }),
  ];

  it('returns all when filters are empty', () => {
    expect(filterDeployments(items, { query: '', status: '' })).toHaveLength(3);
  });

  it('filters by status', () => {
    const r = filterDeployments(items, { query: '', status: 'planning' });
    expect(r.map((d) => d.id)).toEqual([1, 3]);
  });

  it('text query searches name, group, and description case-insensitively', () => {
    expect(filterDeployments(items, { query: 'edge', status: '' }).map((d) => d.id)).toEqual([2]);
    expect(filterDeployments(items, { query: 'CORE', status: '' }).map((d) => d.id)).toEqual([1]);
    expect(filterDeployments(items, { query: 'misc', status: '' }).map((d) => d.id)).toEqual([3]);
  });

  it('status and query compose', () => {
    const r = filterDeployments(items, { query: 'lab', status: 'planning' });
    expect(r.map((d) => d.id)).toEqual([3]);
  });
});

describe('pendingRowAction', () => {
  const pendingOf = (...keys: string[]) => (key: string) => keys.includes(key);

  it('names the action in flight on that row only', () => {
    const isPending = pendingOf(rowActionKey('rollback', 3));
    expect(pendingRowAction(3, isPending)).toBe('rollback');
    expect(pendingRowAction(30, isPending)).toBeNull();
    expect(pendingRowAction(4, isPending)).toBeNull();
  });

  it('is null for an idle row', () => {
    expect(pendingRowAction(1, pendingOf())).toBeNull();
  });
});

describe('formatMetricValue', () => {
  it('formats numbers and numeric strings to one decimal', () => {
    expect(formatMetricValue(12.34, 'N/A')).toBe('12.3');
    expect(formatMetricValue('7.25', 'N/A')).toBe('7.3');
  });

  it('falls back for missing or non-numeric values', () => {
    for (const v of [null, undefined, '', '  ', 'high', {}, [], true, Number.NaN]) {
      expect(formatMetricValue(v, 'N/A')).toBe('N/A');
    }
  });

  it('signs a delta when asked', () => {
    expect(formatMetricValue(2, '-', true)).toBe('+2.0');
    expect(formatMetricValue(0, '-', true)).toBe('+0.0');
    expect(formatMetricValue('-1.5', '-', true)).toBe('-1.5');
    expect(formatMetricValue(null, '-', true)).toBe('-');
  });
});

describe('verificationMetricRows', () => {
  const check = (over: Partial<DeploymentCheckpoint>): DeploymentCheckpoint => ({
    id: 1,
    deployment_id: 1,
    phase: 'verify',
    check_type: 'metric_health',
    status: 'passed',
    hostname: 'edge-sw-01',
    ip_address: '192.0.2.10',
    ...over,
  });

  it('renders a metric the server stored as a string', () => {
    const rows = verificationMetricRows([
      check({
        result: JSON.stringify({
          details: [{ metric: 'cpu', pre: '10.04', post: 12, delta: '1.96', concern: false }],
        }),
      }),
    ]);
    expect(rows).toEqual([
      { host: 'edge-sw-01', metric: 'cpu', pre: '10.0', post: '12.0', delta: '+2.0', concern: false },
    ]);
  });

  it('skips other checks and results that are not a details list', () => {
    const rows = verificationMetricRows([
      check({ check_type: 'reachability', result: JSON.stringify({ details: [{ metric: 'x' }] }) }),
      check({ result: 'not json' }),
      check({ result: 'null' }),
      check({ result: JSON.stringify({ details: 'cpu' }) }),
      check({ result: JSON.stringify({ details: [null, { metric: 'mem', concern: true }] }), hostname: null }),
    ]);
    expect(rows).toEqual([
      { host: '192.0.2.10', metric: 'mem', pre: 'N/A', post: 'N/A', delta: '-', concern: true },
    ]);
  });
});
