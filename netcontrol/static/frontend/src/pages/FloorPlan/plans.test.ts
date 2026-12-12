// The open plan, the plan confirmations' wording and the upload loop of the
// Floor Plans page.
import { describe, expect, it, vi } from 'vitest';

import type { GeoFloorPlan } from '@/api/floorPlan';

import {
  activePlan,
  deletePlanMessage,
  MAX_PLAN_IMAGE_BYTES,
  makeMainMessage,
  settleUpload,
  uploadInOrder,
} from './plans';

function plan(id: number, name: string, isMain = false): GeoFloorPlan {
  return {
    id,
    floor_id: 3,
    name,
    image_filename: `plan_${id}.png`,
    sort_order: id,
    is_main: isMain,
    created_at: '2026-12-01T10:00:00',
    updated_at: '2026-12-01T10:00:00',
  };
}

const MAIN = plan(7, 'Warehouse', true);
const DOCK = plan(8, 'Dock');

const file = (name: string, size = 10) => new File([new Uint8Array(size)], name, { type: 'image/png' });

describe('activePlan', () => {
  it('opens the chosen plan, else the main one, else the first, else none', () => {
    expect(activePlan([MAIN, DOCK], 8)).toBe(DOCK);
    expect(activePlan([MAIN, DOCK], null)).toBe(MAIN);
    // A chosen plan that is gone (deleted, or of another floor) falls back.
    expect(activePlan([MAIN, DOCK], 99)).toBe(MAIN);
    expect(activePlan([DOCK, { ...MAIN, is_main: false }], null)).toBe(DOCK);
    expect(activePlan([DOCK, MAIN], null)).toBe(MAIN);
    expect(activePlan([], 8)).toBeNull();
    expect(activePlan(undefined, null)).toBeNull();
  });
});

describe('deletePlanMessage', () => {
  it('names the plan and its pins', () => {
    expect(deletePlanMessage(DOCK, 3, 2)).toBe('Delete plan "Dock" and its 3 device pins?\n\nHosts are not changed.');
    expect(deletePlanMessage(DOCK, 1, 2)).toContain('and its 1 device pin?');
    expect(deletePlanMessage(DOCK, null, 2)).toContain('and all its device pins?');
  });

  it('says the next plan becomes the main one only when others exist', () => {
    expect(deletePlanMessage(MAIN, 0, 2)).toContain('the next plan becomes the main one');
    expect(deletePlanMessage(MAIN, 0, 1)).not.toContain('main one');
    expect(deletePlanMessage(DOCK, 0, 2)).not.toContain('main one');
  });
});

describe('makeMainMessage', () => {
  it('says what the main plan is for, and asks to check the access points when there are some', () => {
    const plain = makeMainMessage(DOCK, 0);
    expect(plain).toContain('Make "Dock" the main plan of this floor?');
    expect(plain).toContain('The AP Planner and its map exports draw this floor on the main plan.');
    expect(plain).not.toContain('access point');
    expect(makeMainMessage(DOCK, undefined)).toBe(plain);
    expect(makeMainMessage(DOCK, 4)).toContain(
      "The floor's 4 access points keep their positions. Check them on the new drawing in the AP Planner.",
    );
    expect(makeMainMessage(DOCK, 1)).toContain("The floor's 1 access point keeps its position.");
  });
});

describe('uploadInOrder', () => {
  it('sends one file at a time, in order, and returns every plan created', async () => {
    let inFlight = 0;
    let most = 0;
    const order: string[] = [];
    const progress: number[] = [];
    const upload = vi.fn(async (f: File) => {
      inFlight += 1;
      most = Math.max(most, inFlight);
      order.push(f.name);
      await new Promise((resolve) => setTimeout(resolve, 1));
      inFlight -= 1;
      return f.name.replace('.png', '');
    });

    const outcome = await uploadInOrder([file('Dock.png'), file('Mezzanine.png'), file('Yard.png')], upload, (n) =>
      progress.push(n),
    );

    expect(outcome).toEqual({ created: ['Dock', 'Mezzanine', 'Yard'], failed: [] });
    expect(order).toEqual(['Dock.png', 'Mezzanine.png', 'Yard.png']);
    expect(most).toBe(1);
    expect(progress).toEqual([1, 2, 3]);
  });

  it('lists a file that fails with the server message and keeps the others', async () => {
    const upload = vi.fn(async (f: File) => {
      if (f.name === 'notes.txt') throw new Error('Unsupported image type.');
      return f.name;
    });

    const outcome = await uploadInOrder([file('Dock.png'), file('notes.txt'), file('Yard.png')], upload);

    expect(outcome.created).toEqual(['Dock.png', 'Yard.png']);
    expect(outcome.failed).toEqual([{ name: 'notes.txt', message: 'Unsupported image type.' }]);
    expect(upload).toHaveBeenCalledTimes(3);
  });

  it('does not send a file over 20 MB', async () => {
    const upload = vi.fn(async (f: File) => f.name);
    const outcome = await uploadInOrder([file('huge.png', MAX_PLAN_IMAGE_BYTES + 1), file('Dock.png')], upload);
    expect(upload).toHaveBeenCalledTimes(1);
    expect(outcome.created).toEqual(['Dock.png']);
    expect(outcome.failed[0].name).toBe('huge.png');
    expect(outcome.failed[0].message).toContain('larger than 20 MB');
  });

  it('a run where every file worked hands over the plans and closes the dialog', async () => {
    const outcome = await uploadInOrder([file('Dock.png'), file('Yard.png')], async (f) => f.name);
    const on = { uploaded: vi.fn(), close: vi.fn(), failures: vi.fn() };
    settleUpload(outcome, on);
    expect(on.uploaded).toHaveBeenCalledWith(['Dock.png', 'Yard.png']);
    expect(on.close).toHaveBeenCalledOnce();
    expect(on.failures).not.toHaveBeenCalled();
  });

  it('a run where one file failed keeps the others, lists it and stays open', async () => {
    const outcome = await uploadInOrder([file('Dock.png'), file('notes.txt'), file('Yard.png')], async (f) => {
      if (f.name === 'notes.txt') throw new Error('Unsupported image type.');
      return f.name;
    });
    const on = { uploaded: vi.fn(), close: vi.fn(), failures: vi.fn() };
    settleUpload(outcome, on);
    expect(on.uploaded).toHaveBeenCalledWith(['Dock.png', 'Yard.png']);
    expect(on.close).not.toHaveBeenCalled();
    expect(on.failures).toHaveBeenCalledWith(2, [{ name: 'notes.txt', message: 'Unsupported image type.' }]);
  });

  it('a run where nothing worked hands over nothing', () => {
    const on = { uploaded: vi.fn(), close: vi.fn(), failures: vi.fn() };
    settleUpload({ created: [], failed: [{ name: 'scan.png', message: 'Too large.' }] }, on);
    expect(on.uploaded).not.toHaveBeenCalled();
    expect(on.failures).toHaveBeenCalledWith(0, [{ name: 'scan.png', message: 'Too large.' }]);
  });

  it('stops before the next file once stopped', async () => {
    let stop = false;
    const upload = vi.fn(async (f: File) => {
      stop = true;
      return f.name;
    });
    const outcome = await uploadInOrder([file('Dock.png'), file('Yard.png')], upload, undefined, () => stop);
    expect(outcome.created).toEqual(['Dock.png']);
    expect(upload).toHaveBeenCalledTimes(1);
  });
});
