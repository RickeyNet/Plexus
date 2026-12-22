import { MutationObserver, QueryClient, QueryObserver } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  type ApPlacement,
  apPlannerApi,
  apPlannerKeys,
  apPlannerMutations,
  importJobQueryOptions,
} from './apPlanner';

interface Sent {
  url: string;
  method: string;
  body: unknown;
}

/** A fetch that records each request and answers it from `answer(url, method)`. */
function stubFetch(answer: (url: string, method: string) => { status?: number; body?: unknown }) {
  const sent: Sent[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      sent.push({ url, method, body: typeof init?.body === 'string' ? JSON.parse(init.body) : init?.body });
      const { status = 200, body } = answer(url, method);
      return new Response(body === undefined ? null : JSON.stringify(body), {
        status,
        headers: body === undefined ? {} : { 'content-type': 'application/json' },
      });
    }),
  );
  return sent;
}

function client() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.spyOn(qc, 'invalidateQueries');
  return qc;
}

function invalidated(qc: QueryClient): unknown[] {
  return vi.mocked(qc.invalidateQueries).mock.calls.map(([filters]) => filters?.queryKey);
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 20));

const AP: ApPlacement = {
  id: 7,
  floor_id: 3,
  org_ref: null,
  serial: null,
  name: 'AP-Lobby-01',
  vendor_name: 'AP-Lobby-01',
  name_state: 'same',
  model: '',
  mac: '',
  x_pct: 0.5,
  y_pct: 0.25,
  position_source: 'manual',
  locked: true,
  needs_review: false,
  lat: null,
  lng: null,
  radios: [],
  observed: [],
  observed_at: null,
  rf_profile: '',
  notes: '',
  status: '',
  clients: null,
  utilization: [],
  created_at: '2026-12-01T10:00:00',
  updated_at: '2026-12-01T10:00:00',
};

afterEach(() => vi.unstubAllGlobals());

describe('apPlannerApi requests', () => {
  it('sends each call to its route with its body', async () => {
    const sent = stubFetch((url, method) => {
      if (method === 'DELETE') return { status: 204 };
      if (url.endsWith('/auto-place')) return { body: { placed: 2, method: 'corners', skipped_no_location: 1, message: '' } };
      if (url.endsWith('/geo/meraki/import')) return { status: 202, body: { job_id: 'job-1' } };
      return { body: method === 'GET' && url.endsWith('/aps') ? [AP] : AP };
    });
    const radios = [{ band: '5' as const, enabled: true, channel: 36, width_mhz: 40, power_dbm: 14 }];

    await apPlannerApi.list(3);
    await apPlannerApi.create(3, { name: 'AP-Lobby-01', x_pct: 0.5, y_pct: 0.25, radios });
    await apPlannerApi.update(3, 7, { name: 'AP-Lobby-01', notes: '', radios });
    await apPlannerApi.remove(3, 7);
    await apPlannerApi.resetPosition(3, 7);
    await apPlannerApi.autoPlace(3);
    await apPlannerApi.merakiNetworks();
    await apPlannerApi.startImport({ org_ref: 1, network_id: 'L_100', site_id: null, fallback_floor_id: null, read_radios: true });
    await apPlannerApi.importJob('job-1');

    expect(sent.map((s) => `${s.method} ${s.url}`)).toEqual([
      'GET /api/geo/floors/3/aps',
      'POST /api/geo/floors/3/aps',
      'PUT /api/geo/floors/3/aps/7',
      'DELETE /api/geo/floors/3/aps/7',
      'POST /api/geo/floors/3/aps/7/reset-position',
      'POST /api/geo/floors/3/aps/auto-place',
      'GET /api/geo/meraki/networks',
      'POST /api/geo/meraki/import',
      'GET /api/geo/meraki/import/job-1',
    ]);
    expect(sent[1].body).toEqual({ name: 'AP-Lobby-01', x_pct: 0.5, y_pct: 0.25, radios });
    expect(sent[2].body).toEqual({ name: 'AP-Lobby-01', notes: '', radios });
    expect(sent[7].body).toEqual({ org_ref: 1, network_id: 'L_100', site_id: null, fallback_floor_id: null, read_radios: true });
  });
});

describe('apPlannerMutations', () => {
  it('a move stores the saved AP and refreshes the floor and the AP counts', async () => {
    const moved = { ...AP, x_pct: 0.75 };
    const sent = stubFetch(() => ({ body: moved }));
    const qc = client();
    qc.setQueryData(apPlannerKeys.aps(3), [AP, { ...AP, id: 8 }]);

    await new MutationObserver(qc, apPlannerMutations(qc).update).mutate({
      floorId: 3,
      apId: 7,
      body: { x_pct: 0.75, y_pct: 0.25 },
    });

    expect(sent[0]).toMatchObject({ method: 'PUT', url: '/api/geo/floors/3/aps/7', body: { x_pct: 0.75, y_pct: 0.25 } });
    expect(qc.getQueryData<ApPlacement[]>(apPlannerKeys.aps(3))?.map((a) => a.x_pct)).toEqual([0.75, 0.5]);
    expect(invalidated(qc)).toEqual(
      expect.arrayContaining([['geo', 'floor', 3], ['geo', 'site'], ['geo', 'sites'], ['geo', 'overview']]),
    );
  });

  it('a delete refreshes the floor its AP was on', async () => {
    stubFetch(() => ({ status: 204 }));
    const qc = client();
    await new MutationObserver(qc, apPlannerMutations(qc).remove).mutate({ floorId: 4, apId: 9 });
    expect(invalidated(qc)).toContainEqual(['geo', 'floor', 4]);
  });

  it('the floor key covers its AP list, the import job key stays outside geo', () => {
    expect(apPlannerKeys.aps(3).slice(0, 3)).toEqual(['geo', 'floor', 3]);
    expect(apPlannerKeys.importJob('job-1')[0]).not.toBe('geo');
  });
});

describe('importJobQueryOptions', () => {
  it('refreshes every geo query once the import settles', async () => {
    stubFetch(() => ({
      body: {
        job_id: 'job-1',
        status: 'completed',
        progress: { phase: 'done', done: 3, total: 3 },
        result: { site_id: 2, floors: [], aps_placed: 3, aps_unplaced: 0, aps_kept: 0, aps_added: 3, aps_unassigned: [], radios_read: 3, warnings: [], source_id: 4 },
      },
    }));
    const qc = client();
    const observer = new QueryObserver(qc, importJobQueryOptions(qc, 'job-1'));
    const unsubscribe = observer.subscribe(() => {});
    await flush();
    expect(observer.getCurrentResult().data?.status).toBe('completed');
    expect(observer.getCurrentResult().data?.result).toMatchObject({ aps_added: 3, source_id: 4 });
    expect(invalidated(qc)).toContainEqual(['geo']);
    unsubscribe();
  });

  it('does not refresh while the import runs, and waits for a job id', async () => {
    const sent = stubFetch(() => ({
      body: { job_id: 'job-2', status: 'running', progress: { phase: 'floors', done: 1, total: 4 } },
    }));
    const qc = client();
    const idle = new QueryObserver(qc, importJobQueryOptions(qc, null));
    const stopIdle = idle.subscribe(() => {});
    const observer = new QueryObserver(qc, importJobQueryOptions(qc, 'job-2'));
    const unsubscribe = observer.subscribe(() => {});
    await flush();
    expect(sent.map((s) => s.url)).toEqual(['/api/geo/meraki/import/job-2']);
    expect(invalidated(qc)).toEqual([]);
    unsubscribe();
    stopIdle();
  });
});

describe('AP planner links and pending APs', () => {
  it('sends the link and pending routes with their bodies', async () => {
    const sent = stubFetch((url, method) => {
      if (method === 'DELETE') return { status: 204 };
      if (url.endsWith('/sync')) return { status: 202, body: { job_id: 'job-7' } };
      if (url.endsWith('/pending')) return { body: { total: 0, sites: [] } };
      return { body: {} };
    });
    await apPlannerApi.pending();
    await apPlannerApi.updateSource(11, { auto_sync: false, fallback_floor_id: null });
    await apPlannerApi.removeSource(11);
    await apPlannerApi.syncSource(11);
    expect(sent.map((s) => `${s.method} ${s.url}`)).toEqual([
      'GET /api/geo/aps/pending',
      'PUT /api/geo/ap-sources/11',
      'DELETE /api/geo/ap-sources/11',
      'POST /api/geo/ap-sources/11/sync',
    ]);
    expect(sent[1].body).toEqual({ auto_sync: false, fallback_floor_id: null });
  });

  it('a change to an AP refreshes the pending list the Dashboard shares', async () => {
    stubFetch(() => ({ body: { ...AP, needs_review: false } }));
    const qc = client();
    await new MutationObserver(qc, apPlannerMutations(qc).update).mutate({
      floorId: 3,
      apId: 7,
      body: { needs_review: false },
    });
    expect(invalidated(qc)).toContainEqual(apPlannerKeys.pending);
    expect(apPlannerKeys.pending[0]).toBe('geo');
  });

  it('a floor move takes the AP off its old floor, adds it to the new one and refreshes both', async () => {
    const moved = { ...AP, floor_id: 5, x_pct: null, y_pct: null };
    const sent = stubFetch(() => ({ body: moved }));
    const qc = client();
    qc.setQueryData(apPlannerKeys.aps(3), [AP, { ...AP, id: 8 }]);
    qc.setQueryData(apPlannerKeys.aps(5), []);
    await new MutationObserver(qc, apPlannerMutations(qc).update).mutate({ floorId: 3, apId: 7, body: { floor_id: 5 } });
    expect(sent[0]).toMatchObject({ method: 'PUT', url: '/api/geo/floors/3/aps/7', body: { floor_id: 5 } });
    expect(qc.getQueryData<ApPlacement[]>(apPlannerKeys.aps(3))?.map((a) => a.id)).toEqual([8]);
    expect(qc.getQueryData<ApPlacement[]>(apPlannerKeys.aps(5))?.map((a) => a.id)).toEqual([7]);
    expect(invalidated(qc)).toEqual(expect.arrayContaining([['geo', 'floor', 3], ['geo', 'floor', 5]]));
  });

  it('a link change or unlink refreshes the site and the pending list', async () => {
    stubFetch((_url, method) => (method === 'DELETE' ? { status: 204 } : { body: {} }));
    const qc = client();
    await new MutationObserver(qc, apPlannerMutations(qc).updateSource).mutate({ sourceId: 11, body: { auto_sync: true } });
    await new MutationObserver(qc, apPlannerMutations(qc).removeSource).mutate(11);
    const keys = invalidated(qc);
    expect(keys.filter((k) => JSON.stringify(k) === JSON.stringify(['geo', 'site']))).toHaveLength(2);
    expect(keys.filter((k) => JSON.stringify(k) === JSON.stringify(apPlannerKeys.pending))).toHaveLength(2);
  });
});
