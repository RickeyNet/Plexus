import { describe, expect, it } from 'vitest';

import type { ApPlacement } from '@/api/apPlanner';
import type { GeoFloor } from '@/api/floorPlan';

import {
  defaultScope,
  EVERY_FLOOR,
  type ExportDeps,
  exportFileName,
  exportMaps,
  type ExportPage,
  type ExportProgress,
  type ExportRequest,
  packExport,
  runMapExport,
  scopeChoices,
  SKIP_IMAGE_FAILED,
  SKIP_NO_IMAGE,
  zipEntryNames,
} from './exportRunner';

function floor(id: number, site_id: number, name: string, image = true): GeoFloor {
  return { id, site_id, name, image_filename: image ? `floor_${id}.png` : null, image_width: 1200, image_height: 800 };
}

const SITES = [
  { id: 1, name: 'Example HQ' },
  { id: 2, name: 'Branch North' },
];
const FLOORS: Record<number, GeoFloor[]> = {
  1: [floor(11, 1, 'Level 1'), floor(12, 1, 'Level 2', false), floor(13, 1, 'Level 3')],
  2: [floor(21, 2, 'Ground')],
};

const APS: ApPlacement[] = [];

/** Fake reads and drawing that log what they were asked, and how many draws ran at once. */
function fakeDeps(over: Partial<ExportDeps> = {}) {
  const log: string[] = [];
  let inFlight = 0;
  let maxInFlight = 0;
  const deps: ExportDeps = {
    sites: async () => SITES,
    siteFloors: async (id) => FLOORS[id] ?? [],
    floorAps: async (id) => {
      log.push(`aps ${id}`);
      return APS;
    },
    loadImage: async (f) => {
      log.push(`image ${f.id}`);
      return { image: {} as CanvasImageSource, natural: { width: 1200, height: 800 } };
    },
    draw: async (_image, target) => {
      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      log.push(`draw ${target.siteName} / ${target.floor.name}`);
      await new Promise((resolve) => setTimeout(resolve, 1));
      inFlight -= 1;
      return { bytes: new Uint8Array([target.floor.id]), width: 1680, height: 1000 };
    },
    ...over,
  };
  return { deps, log, maxInFlight: () => maxInFlight };
}

function request(extra: Partial<ExportRequest> = {}): ExportRequest {
  return {
    scope: 'site',
    format: 'png',
    band: '5',
    view: 'coverage',
    environment: 'office',
    site: SITES[0],
    floor: FLOORS[1][0],
    ...extra,
  };
}

describe('runMapExport', () => {
  it('draws the floors in order, one at a time, and reports progress', async () => {
    const { deps, log, maxInFlight } = fakeDeps();
    const progress: ExportProgress[] = [];
    const run = await runMapExport(request({ scope: 'all' }), deps, { onProgress: (p) => progress.push(p) });
    expect(run.cancelled).toBe(false);
    expect(run.total).toBe(4);
    expect(run.pages.map((p) => `${p.siteName} / ${p.floorName}`)).toEqual([
      'Example HQ / Level 1',
      'Example HQ / Level 3',
      'Branch North / Ground',
    ]);
    expect(log.filter((l) => l.startsWith('draw'))).toEqual([
      'draw Example HQ / Level 1',
      'draw Example HQ / Level 3',
      'draw Branch North / Ground',
    ]);
    expect(maxInFlight()).toBe(1);
    const drawing = progress.filter((p) => p.total > 0);
    expect(drawing.map((p) => [p.done, p.current])).toEqual([
      [0, 'Example HQ · Level 1'],
      [1, 'Example HQ · Level 2'],
      [2, 'Example HQ · Level 3'],
      [3, 'Branch North · Ground'],
      [4, null],
    ]);
    expect(progress[0]).toEqual({ done: 0, total: 0, current: 'Reading the floors of Example HQ' });
  });

  it('skips a floor without an image with its reason, without reading its APs', async () => {
    const { deps, log } = fakeDeps();
    const run = await runMapExport(request(), deps);
    expect(run.skipped).toEqual([{ siteName: 'Example HQ', floorName: 'Level 2', reason: SKIP_NO_IMAGE }]);
    expect(log).not.toContain('aps 12');
    expect(run.pages).toHaveLength(2);
  });

  it('goes on after a floor whose APs, image or drawing fails, and after a site whose floors fail', async () => {
    const { deps } = fakeDeps({
      siteFloors: async (id) => {
        if (id === 2) throw new Error('Not found');
        return FLOORS[id];
      },
      floorAps: async (id) => {
        if (id === 13) throw new Error('Server error');
        return APS;
      },
      loadImage: async () => {
        throw new Error('404');
      },
    });
    const run = await runMapExport(request({ scope: 'all' }), deps);
    expect(run.pages).toEqual([]);
    expect(run.skipped).toEqual([
      { siteName: 'Branch North', floorName: EVERY_FLOOR, reason: 'The floors could not be read: Not found' },
      { siteName: 'Example HQ', floorName: 'Level 1', reason: SKIP_IMAGE_FAILED },
      { siteName: 'Example HQ', floorName: 'Level 2', reason: SKIP_NO_IMAGE },
      { siteName: 'Example HQ', floorName: 'Level 3', reason: 'The APs could not be read: Server error' },
    ]);

    const failing = fakeDeps({
      draw: async (_image, target) => {
        if (target.floor.id === 11) throw new Error('The browser could not encode the picture.');
        return { bytes: new Uint8Array([1]), width: 10, height: 10 };
      },
    });
    const partial = await runMapExport(request(), failing.deps);
    expect(partial.pages.map((p) => p.floorName)).toEqual(['Level 3']);
    expect(partial.skipped[0]).toEqual({
      siteName: 'Example HQ',
      floorName: 'Level 1',
      reason: 'The map could not be drawn or saved: The browser could not encode the picture.',
    });
  });

  it('stops after the floor being drawn when cancelled, and saves nothing', async () => {
    const controller = new AbortController();
    const base = fakeDeps();
    const { deps, log } = fakeDeps({
      draw: async (image, target, aps, settings) => {
        controller.abort();
        return base.deps.draw(image, target, aps, settings);
      },
    });
    const { run, file } = await exportMaps(request({ scope: 'all' }), deps, { signal: controller.signal });
    expect(run.cancelled).toBe(true);
    expect(run.pages.map((p) => p.floorName)).toEqual(['Level 1']);
    expect(log).not.toContain('image 13');
    expect(file).toBeNull();
  });

  it('draws only the floor on screen for This floor', async () => {
    const { deps, log } = fakeDeps({
      siteFloors: async () => {
        throw new Error('not read');
      },
    });
    const run = await runMapExport(request({ scope: 'floor', floor: FLOORS[1][2] }), deps);
    expect(run.pages.map((p) => p.floorName)).toEqual(['Level 3']);
    expect(log).toEqual(['aps 13', 'image 13', 'draw Example HQ / Level 3']);
  });
});

describe('file names', () => {
  const date = new Date(2026, 11, 9, 10, 0, 0);

  it('names a floor, a site and every site', () => {
    const name = (scope: 'floor' | 'site' | 'all', format: 'png' | 'pdf') =>
      exportFileName({ scope, format, band: '2.4', view: 'channels' }, 'Example HQ', 'Level 1', date);
    expect(name('floor', 'png')).toBe('Example-HQ-Level-1-ap-map-2.4GHz-channels.png');
    expect(name('floor', 'pdf')).toBe('Example-HQ-Level-1-ap-map-2.4GHz-channels.pdf');
    expect(name('site', 'png')).toBe('Example-HQ-ap-maps-2.4GHz-channels.zip');
    expect(name('site', 'pdf')).toBe('Example-HQ-ap-maps-2.4GHz-channels.pdf');
    expect(name('all', 'png')).toBe('ap-maps-2.4GHz-channels-2026-12-09.zip');
    expect(name('all', 'pdf')).toBe('ap-maps-2.4GHz-channels-2026-12-09.pdf');
  });

  it('gives each zip entry a safe, unique name under its site', () => {
    expect(
      zipEntryNames([
        { siteName: 'Example HQ', floorName: 'Level 1' },
        { siteName: 'Example HQ', floorName: 'Level 1' },
        { siteName: 'Example HQ', floorName: 'level 1' },
        { siteName: 'Branch / North', floorName: 'Ground: east' },
        { siteName: '', floorName: '***' },
      ]),
    ).toEqual([
      'Example-HQ/Level-1.png',
      'Example-HQ/Level-1-2.png',
      'Example-HQ/level-1-3.png',
      'Branch-North/Ground-east.png',
      'site/floor.png',
    ]);
  });
});

describe('packExport', () => {
  const page = (floorName: string, bytes: number[]): ExportPage => ({
    siteName: 'Example HQ',
    floorName,
    bytes: new Uint8Array(bytes),
    width: 1680,
    height: 1000,
  });
  const jpeg = [0xff, 0xd8, 0xff, 0xc0, 0x00, 0x11, 8, 0x03, 0xe8, 0x06, 0x90, 3, 1, 0x11, 0, 2, 0x11, 0, 3, 0x11, 0, 0xff, 0xd9];

  it('saves a single floor as a bare PNG', async () => {
    const file = packExport(request({ scope: 'floor' }), [page('Level 1', [0x89, 0x50])]);
    expect(file?.name).toBe('Example-HQ-Level-1-ap-map-5GHz-coverage.png');
    expect(file?.blob.type).toBe('image/png');
    expect([...new Uint8Array(await (file as { blob: Blob }).blob.arrayBuffer())]).toEqual([0x89, 0x50]);
  });

  it('zips the PNGs of a site, each under its own name', async () => {
    const file = packExport(request(), [page('Level 1', [1]), page('Level 1', [2])]);
    expect(file?.name).toBe('Example-HQ-ap-maps-5GHz-coverage.zip');
    expect(file?.blob.type).toBe('application/zip');
    const text = new TextDecoder('latin1').decode(await (file as { blob: Blob }).blob.arrayBuffer());
    expect(text.startsWith('PK\x03\x04')).toBe(true);
    expect(text).toContain('Example-HQ/Level-1.png');
    expect(text).toContain('Example-HQ/Level-1-2.png');
  });

  it('puts every floor on a page of one PDF', async () => {
    const file = packExport(request({ format: 'pdf' }), [page('Level 1', jpeg), page('Level 3', jpeg)]);
    expect(file?.name).toBe('Example-HQ-ap-maps-5GHz-coverage.pdf');
    const text = new TextDecoder('latin1').decode(await (file as { blob: Blob }).blob.arrayBuffer());
    expect(text.startsWith('%PDF-1.4')).toBe(true);
    expect(text).toContain('/Count 2');
  });

  it('saves nothing when no floor was drawn', () => {
    expect(packExport(request(), [])).toBeNull();
  });
});

describe('scopeChoices', () => {
  const site = { siteName: 'Example HQ', siteCount: 2 };

  it('offers every scope with something to draw, and says why the others are off', () => {
    const noImage = scopeChoices({ ...site, floor: FLOORS[1][1], siteFloors: FLOORS[1] });
    expect(noImage.map((c) => [c.key, c.disabledReason])).toEqual([
      ['floor', 'This floor has no floor plan image.'],
      ['site', null],
      ['all', null],
    ]);
    expect(defaultScope(noImage)).toBe('site');

    const bare = [floor(31, 3, 'Annex', false)];
    const lone = scopeChoices({ siteName: 'Example Annex', siteCount: 1, floor: bare[0], siteFloors: bare });
    expect(lone.map((c) => c.disabledReason)).toEqual([
      'This floor has no floor plan image.',
      'No floor of Example Annex has a floor plan image.',
      'Example Annex is the only site and none of its floors has an image.',
    ]);
    expect(defaultScope(lone)).toBeNull();

    expect(defaultScope(scopeChoices({ ...site, floor: FLOORS[1][0], siteFloors: FLOORS[1] }))).toBe('floor');
  });
});
