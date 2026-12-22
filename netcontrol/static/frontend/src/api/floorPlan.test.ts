// Floor plan API: the plan routes, the plan-scoped pin routes and what each
// mutation refreshes or writes into the cached floor.
import { MutationObserver, QueryClient, QueryObserver } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  type GeoFloor,
  type GeoFloorPlan,
  floorImageUrl,
  floorPlacementsKey,
  floorPlacementsQueryOptions,
  floorPlanImageUrl,
  floorPlanMutations,
} from './floorPlan';

interface Sent {
  url: string;
  method: string;
  body: unknown;
}

/** A fetch that records each request and answers it with `answer(url, method)`. */
function stubFetch(answer: (url: string, method: string) => unknown) {
  const sent: Sent[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      sent.push({ url, method, body: typeof init?.body === 'string' ? JSON.parse(init.body) : init?.body });
      return new Response(JSON.stringify(answer(url, method)), {
        status: 200,
        headers: { 'content-type': 'application/json' },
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

function plan(id: number, name: string, isMain = false): GeoFloorPlan {
  return {
    id,
    floor_id: 3,
    name,
    image_filename: `plan_${id}_0a1b2c.png`,
    sort_order: id,
    is_main: isMain,
    created_at: '2026-12-01T10:00:00',
    updated_at: '2026-12-01T10:00:00',
  };
}

const FLOOR: GeoFloor = {
  id: 3,
  site_id: 1,
  name: 'Warehouse',
  image_filename: 'plan_7_0a1b2c.png',
  plans: [plan(7, 'Warehouse', true), plan(8, 'Dock')],
};

const imageFile = (name = 'Mezzanine.png') => new File(['x'], name, { type: 'image/png' });

afterEach(() => vi.unstubAllGlobals());

describe('image URLs', () => {
  it('a plan image is under its floor, cache-busted by its file name', () => {
    expect(floorPlanImageUrl(3, 7, 'plan_7_0a1b2c.png')).toBe('/api/geo/floors/3/plans/7/image?t=plan_7_0a1b2c.png');
    expect(floorPlanImageUrl(3, 7)).toBe('/api/geo/floors/3/plans/7/image');
  });

  it('the floor image (the main plan, for the AP Planner) keeps its URL', () => {
    expect(floorImageUrl(3, 5)).toBe('/api/geo/floors/3/image?t=5');
  });
});

describe('floorPlacementsQueryOptions', () => {
  it("reads one plan's pins, keyed under the floor", async () => {
    const sent = stubFetch(() => [{ host_id: 42, plan_id: 8, hostname: 'sw-dock-01', x_pct: 0.5, y_pct: 0.5 }]);
    const qc = client();
    const observer = new QueryObserver(qc, floorPlacementsQueryOptions(3, 8));
    const unsubscribe = observer.subscribe(() => {});
    await flush();
    expect(sent.map((s) => `${s.method} ${s.url}`)).toEqual(['GET /api/geo/floors/3/placements?plan_id=8']);
    expect(observer.getCurrentResult().data?.[0].plan_id).toBe(8);
    expect(floorPlacementsKey(3, 8)).toEqual(['geo', 'floor', 3, 'placements', 8]);
    unsubscribe();
  });

  it('waits for a plan', async () => {
    const sent = stubFetch(() => []);
    const qc = client();
    const observer = new QueryObserver(qc, floorPlacementsQueryOptions(3, null));
    const unsubscribe = observer.subscribe(() => {});
    await flush();
    expect(sent).toEqual([]);
    unsubscribe();
  });
});

describe('floorPlanMutations', () => {
  it('uploads a plan as one file, named by the server unless a name is given', async () => {
    const sent = stubFetch(() => plan(9, 'Mezzanine'));
    const qc = client();
    qc.setQueryData(['geo', 'floor', 3], FLOOR);
    const upload = floorPlanMutations(qc).uploadPlan;

    await new MutationObserver(qc, upload).mutate({ floorId: 3, file: imageFile() });
    await new MutationObserver(qc, upload).mutate({ floorId: 3, file: imageFile(), name: 'Dock east' });

    expect(sent.map((s) => `${s.method} ${s.url}`)).toEqual([
      'POST /api/geo/floors/3/plans',
      'POST /api/geo/floors/3/plans?name=Dock+east',
    ]);
    const form = sent[0].body as FormData;
    expect(form).toBeInstanceOf(FormData);
    expect((form.get('file') as File).name).toBe('Mezzanine.png');
    expect(qc.getQueryData<GeoFloor>(['geo', 'floor', 3])?.plans?.map((p) => p.id)).toEqual([7, 8, 9]);
    expect(invalidated(qc)).toContainEqual(['geo']);
  });

  it("replaces a plan's image and stores its new file name", async () => {
    const replaced = { ...plan(8, 'Dock'), image_filename: 'plan_8_ffee00.png' };
    const sent = stubFetch(() => replaced);
    const qc = client();
    qc.setQueryData(['geo', 'floor', 3], FLOOR);

    await new MutationObserver(qc, floorPlanMutations(qc).replacePlanImage).mutate({
      floorId: 3,
      planId: 8,
      file: imageFile('dock.svg'),
    });

    expect(sent[0]).toMatchObject({ method: 'POST', url: '/api/geo/floors/3/plans/8/image' });
    expect((sent[0].body as FormData).get('file')).toBeInstanceOf(File);
    const plans = qc.getQueryData<GeoFloor>(['geo', 'floor', 3])?.plans;
    expect(plans?.map((p) => p.image_filename)).toEqual(['plan_7_0a1b2c.png', 'plan_8_ffee00.png']);
    expect(invalidated(qc)).toContainEqual(['geo']);
  });

  it('renames or makes main through PUT; a new main plan clears the old mark', async () => {
    const sent = stubFetch(() => plan(8, 'Dock', true));
    const qc = client();
    qc.setQueryData(['geo', 'floor', 3], FLOOR);

    await new MutationObserver(qc, floorPlanMutations(qc).updatePlan).mutate({
      floorId: 3,
      planId: 8,
      body: { main: true },
    });

    expect(sent[0]).toMatchObject({ method: 'PUT', url: '/api/geo/floors/3/plans/8', body: { main: true } });
    const plans = qc.getQueryData<GeoFloor>(['geo', 'floor', 3])?.plans;
    expect(plans?.map((p) => [p.id, p.is_main])).toEqual([
      [7, false],
      [8, true],
    ]);
  });

  it('deletes a plan, drops it from the cached floor and does not reload its pins', async () => {
    const sent = stubFetch(() => ({ ok: true }));
    const qc = client();
    qc.setQueryData(['geo', 'floor', 3], FLOOR);

    await new MutationObserver(qc, floorPlanMutations(qc).deletePlan).mutate({ floorId: 3, planId: 7 });

    expect(sent[0]).toMatchObject({ method: 'DELETE', url: '/api/geo/floors/3/plans/7' });
    expect(qc.getQueryData<GeoFloor>(['geo', 'floor', 3])?.plans?.map((p) => p.id)).toEqual([8]);
    const filters = vi.mocked(qc.invalidateQueries).mock.calls[0][0];
    expect(filters?.queryKey).toEqual(['geo']);
    const refreshes = (queryKey: readonly unknown[]) =>
      filters?.predicate?.({ queryKey } as Parameters<NonNullable<typeof filters.predicate>>[0]);
    expect(refreshes(floorPlacementsKey(3, 7))).toBe(false);
    expect(refreshes(floorPlacementsKey(3, 8))).toBe(true);
    expect(refreshes(['geo', 'floor', 3])).toBe(true);
  });

  it('saves and removes a pin on its plan and refreshes that plan', async () => {
    const sent = stubFetch(() => ({ host_id: 42, plan_id: 8, x_pct: 0.25, y_pct: 0.6 }));
    const qc = client();
    const mutations = floorPlanMutations(qc);

    await new MutationObserver(qc, mutations.upsertPlacement).mutate({
      floorId: 3,
      planId: 8,
      hostId: 42,
      x_pct: 0.25,
      y_pct: 0.6,
    });
    await new MutationObserver(qc, mutations.deletePlacement).mutate({ floorId: 3, planId: 8, hostId: 42 });

    expect(sent.map((s) => `${s.method} ${s.url}`)).toEqual([
      'PUT /api/geo/floors/3/placements/42',
      'DELETE /api/geo/floors/3/placements/42?plan_id=8',
    ]);
    expect(sent[0].body).toEqual({ x_pct: 0.25, y_pct: 0.6, plan_id: 8 });
    expect(invalidated(qc)).toEqual([
      ['geo', 'floor', 3, 'placements', 8],
      ['geo', 'overview'],
      ['geo', 'floor', 3, 'placements', 8],
      ['geo', 'overview'],
    ]);
  });
});
