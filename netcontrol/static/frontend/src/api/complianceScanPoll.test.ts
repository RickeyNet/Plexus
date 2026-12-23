import { QueryClient, QueryObserver } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { invalidateCompliance, scanJobPollOptions } from './compliance';

const client = vi.hoisted(() => ({ apiRequest: vi.fn() }));

vi.mock('./client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./client')>();
  return { ...actual, apiRequest: client.apiRequest };
});

const MERAKI_JOB_KEY = ['compliance-meraki', 'scan-job', 'job-1'] as const;
const MERAKI_JOB_PATH = '/compliance/meraki/scans/job-1';
const MERAKI_STATUS_KEY = ['compliance-meraki', 'status'] as const;

let qc: QueryClient;
let unsubscribe: Array<() => void>;

/** Watches a query the way a mounted component does, and reports its latest state. */
function watch<T>(options: ConstructorParameters<typeof QueryObserver<T>>[1]) {
  const observer = new QueryObserver<T>(qc, options);
  unsubscribe.push(observer.subscribe(() => {}));
  return () => observer.getCurrentResult();
}

function callsTo(path: string): number {
  return client.apiRequest.mock.calls.filter(([p]) => p === path).length;
}

beforeEach(() => {
  client.apiRequest.mockReset();
  qc = new QueryClient();
  unsubscribe = [];
});

afterEach(() => {
  unsubscribe.forEach((stop) => stop());
  qc.clear();
});

describe('scanJobPollOptions', () => {
  it('settles a Meraki scan job that was running and refreshes the lists once', async () => {
    client.apiRequest.mockImplementation(async (path: string) => {
      // A real request takes a turn of the event loop; without one a poll
      // that loops would hang this test instead of failing it.
      await new Promise((resolve) => setTimeout(resolve, 1));
      return path === MERAKI_JOB_PATH ? { status: 'completed', result: { scan_id: 's1' } } : [];
    });
    // An earlier poll answered "running": a fetch that invalidates its own
    // query is cancelled and restarted only when the query already holds data.
    qc.setQueryData(MERAKI_JOB_KEY, { status: 'running', progress: {} });
    const status = watch<unknown[]>({
      queryKey: MERAKI_STATUS_KEY,
      queryFn: () => client.apiRequest('/compliance/meraki/status'),
    });
    await vi.waitFor(() => expect(status().isSuccess).toBe(true));
    expect(callsTo('/compliance/meraki/status')).toBe(1);

    const job = watch<{ status: string }>(scanJobPollOptions(qc, MERAKI_JOB_KEY, MERAKI_JOB_PATH));
    await vi.waitFor(() => expect(job().data?.status).toBe('completed'));
    // The lists under the same key prefix are refetched ...
    await vi.waitFor(() => expect(callsTo('/compliance/meraki/status')).toBe(2));
    // ... and the poll is not: it stays settled instead of fetching again.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(job().fetchStatus).toBe('idle');
    expect(job().data?.status).toBe('completed');
    expect(callsTo(MERAKI_JOB_PATH)).toBe(1);
    expect(callsTo('/compliance/meraki/status')).toBe(2);
  });

  it('refreshes nothing while the job still runs', async () => {
    client.apiRequest.mockResolvedValue({ status: 'running', progress: {} });
    const spy = vi.spyOn(qc, 'invalidateQueries');
    const job = watch<{ status: string }>(scanJobPollOptions(qc, MERAKI_JOB_KEY, MERAKI_JOB_PATH));
    await vi.waitFor(() => expect(job().data?.status).toBe('running'));
    expect(spy).not.toHaveBeenCalled();
  });

  it('does not poll without a job', () => {
    const job = watch<{ status: string }>(scanJobPollOptions(qc, ['compliance-meraki', 'scan-job', null], null));
    expect(job().fetchStatus).toBe('idle');
    expect(client.apiRequest).not.toHaveBeenCalled();
  });
});

describe('invalidateCompliance', () => {
  it('marks the Meraki queries stale, the excepted one left alone', () => {
    qc.setQueryData(MERAKI_JOB_KEY, { status: 'completed' });
    qc.setQueryData(MERAKI_STATUS_KEY, []);
    invalidateCompliance(qc, MERAKI_JOB_KEY);
    expect(qc.getQueryState(MERAKI_JOB_KEY)?.isInvalidated).toBe(false);
    expect(qc.getQueryState(MERAKI_STATUS_KEY)?.isInvalidated).toBe(true);
  });

  it('marks every compliance query stale when nothing is excepted', () => {
    qc.setQueryData(MERAKI_JOB_KEY, { status: 'completed' });
    qc.setQueryData(['compliance-results'], []);
    invalidateCompliance(qc);
    expect(qc.getQueryState(MERAKI_JOB_KEY)?.isInvalidated).toBe(true);
    expect(qc.getQueryState(['compliance-results'])?.isInvalidated).toBe(true);
  });
});
