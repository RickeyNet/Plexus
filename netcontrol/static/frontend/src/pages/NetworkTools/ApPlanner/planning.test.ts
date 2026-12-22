import { describe, expect, it } from 'vitest';

import type { ApBand, ApPlacement, ApRadio } from '@/api/apPlanner';
import { parseRgb } from '@/lib/themeColors';

import {
  bandEmitters,
  BAND_DEFAULT_MHZ,
  CHANNEL_COLORS,
  channelColors,
  channelSpan,
  CONFLICT_THRESHOLD_DBM,
  coverageBandIndex,
  coverageCanvasColor,
  coverageCssColor,
  COVERAGE_FILL_ALPHA,
  coverageFillColors,
  coverageGrid,
  coverageRadiusM,
  DEFAULT_TX_DBM,
  distanceM,
  findConflicts,
  floorScale,
  metersPerPixel,
  paintCoverage,
  pathLoss1m,
  rssiAt,
  scaleFromPoints,
  spansOverlap,
} from './planning';
import { VALID_CHANNELS } from './radios';

function radio(band: ApRadio['band'], channel: number | null, width: number | null, power: number | null, enabled = true): ApRadio {
  return { band, enabled, channel, width_mhz: width, power_dbm: power };
}

let nextId = 1;
function ap(x: number | null, y: number | null, radios: ApRadio[], extra: Partial<ApPlacement> = {}): ApPlacement {
  const id = nextId++;
  return {
    id,
    floor_id: 1,
    org_ref: null,
    serial: `Q2XX-AAAA-${String(id).padStart(4, '0')}`,
    name: `AP-Test-${id}`,
    vendor_name: `AP-Test-${id}`,
    name_state: 'same',
    model: 'MR46',
    mac: '',
    x_pct: x,
    y_pct: y,
    position_source: x == null ? null : 'manual',
    locked: false,
    needs_review: false,
    lat: null,
    lng: null,
    radios,
    observed: [],
    observed_at: null,
    rf_profile: '',
    notes: '',
    status: 'online',
    clients: null,
    utilization: [],
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
    ...extra,
  };
}

describe('signal model', () => {
  it('has the free-space loss at 1 m of each band', () => {
    expect(pathLoss1m(2437)).toBeCloseTo(40.19, 2);
    expect(pathLoss1m(5500)).toBeCloseTo(47.26, 2);
    expect(pathLoss1m(6500)).toBeCloseTo(48.71, 2);
  });

  it('falls 10·n dB per decade of distance, and counts under 1 m as 1 m', () => {
    const model = { txDbm: 20, fMHz: 5500, n: 3 };
    // 20 dBm + 4 dBi - 47.26 dB
    expect(rssiAt(1, model)).toBeCloseTo(-23.26, 2);
    expect(rssiAt(10, model)).toBeCloseTo(-53.26, 2);
    expect(rssiAt(100, model)).toBeCloseTo(-83.26, 2);
    expect(rssiAt(0.2, model)).toBeCloseTo(rssiAt(1, model), 6);
    expect(rssiAt(10, { ...model, gainDbi: 0 })).toBeCloseTo(-57.26, 2);
  });

  it('gives the radius where the signal reaches a threshold', () => {
    const model = { txDbm: 20, fMHz: 5500, n: 3 };
    const r = coverageRadiusM(-67, model);
    expect(r).toBeCloseTo(28.71, 1);
    expect(rssiAt(r, model)).toBeCloseTo(-67, 6);
    // Denser walls: a shorter radius.
    expect(coverageRadiusM(-67, { ...model, n: 3.5 })).toBeLessThan(r);
    // Too quiet to reach the threshold even at 1 m.
    expect(coverageRadiusM(-20, model)).toBe(0);
  });
});

describe('channelSpan', () => {
  it('builds 2.4 GHz channels from 2407 + 5·ch (14 at 2484)', () => {
    expect(channelSpan('2.4', 1, 20)).toEqual({ lo: 2402, hi: 2422, width: 20 });
    expect(channelSpan('2.4', 6, null)).toEqual({ lo: 2427, hi: 2447, width: 20 });
    expect(channelSpan('2.4', 14, 20)).toEqual({ lo: 2474, hi: 2494, width: 20 });
    // 14 is 20 MHz only.
    expect(channelSpan('2.4', 14, 40).width).toBe(20);
  });

  it('bonds 2.4 GHz 40 MHz upward from 1-7 and downward from 8-13', () => {
    expect(channelSpan('2.4', 1, 40)).toEqual({ lo: 2402, hi: 2442, width: 40 });
    expect(channelSpan('2.4', 11, 40)).toEqual({ lo: 2432, hi: 2472, width: 40 });
  });

  it('tells adjacent 2.4 GHz channels apart from the non-overlapping ones', () => {
    const ch1 = channelSpan('2.4', 1, 20);
    expect(spansOverlap(ch1, channelSpan('2.4', 3, 20))).toBe(true);
    expect(spansOverlap(ch1, channelSpan('2.4', 6, 20))).toBe(false);
    // 1 and 5 only touch at 2422 MHz.
    expect(spansOverlap(ch1, channelSpan('2.4', 5, 20))).toBe(false);
    expect(spansOverlap(channelSpan('2.4', 1, 40), channelSpan('2.4', 6, 20))).toBe(true);
  });

  it('uses the 5 GHz 40/80/160 MHz bonding blocks', () => {
    expect(channelSpan('5', 36, 20)).toEqual({ lo: 5170, hi: 5190, width: 20 });
    expect(channelSpan('5', 40, 40)).toEqual({ lo: 5170, hi: 5210, width: 40 });
    expect(channelSpan('5', 44, 40)).toEqual({ lo: 5210, hi: 5250, width: 40 });
    expect(channelSpan('5', 48, 80)).toEqual({ lo: 5170, hi: 5250, width: 80 });
    expect(channelSpan('5', 149, 80)).toEqual({ lo: 5735, hi: 5815, width: 80 });
    expect(channelSpan('5', 52, 160)).toEqual({ lo: 5170, hi: 5330, width: 160 });
    expect(channelSpan('5', 128, 160)).toEqual({ lo: 5490, hi: 5650, width: 160 });
    expect(channelSpan('5', 165, 160)).toEqual({ lo: 5735, hi: 5895, width: 160 });
    expect(channelSpan('5', 165, 80)).toEqual({ lo: 5815, hi: 5895, width: 80 });
    // No 160 MHz block holds 132-144: the next narrower block is used.
    expect(channelSpan('5', 144, 160)).toEqual({ lo: 5650, hi: 5730, width: 80 });
  });

  it('finds overlap inside a 5 GHz bonded block but not across blocks', () => {
    const wide = channelSpan('5', 36, 80);
    expect(spansOverlap(wide, channelSpan('5', 48, 20))).toBe(true);
    expect(spansOverlap(wide, channelSpan('5', 52, 20))).toBe(false);
    expect(spansOverlap(channelSpan('5', 100, 160), channelSpan('5', 128, 20))).toBe(true);
    expect(spansOverlap(channelSpan('5', 100, 160), channelSpan('5', 132, 20))).toBe(false);
    expect(spansOverlap(channelSpan('5', 36, 20), channelSpan('5', 40, 20))).toBe(false);
  });

  it('aligns 6 GHz blocks from channel 1 in groups of 2, 4 or 8', () => {
    expect(channelSpan('6', 1, 20)).toEqual({ lo: 5945, hi: 5965, width: 20 });
    expect(channelSpan('6', 5, 40)).toEqual({ lo: 5945, hi: 5985, width: 40 });
    expect(channelSpan('6', 37, 80)).toEqual({ lo: 6105, hi: 6185, width: 80 });
    expect(channelSpan('6', 1, 160)).toEqual({ lo: 5945, hi: 6105, width: 160 });
    // Blocks past channel 233 do not exist: narrower ones are used.
    expect(channelSpan('6', 233, 40)).toEqual({ lo: 7105, hi: 7125, width: 20 });
    expect(channelSpan('6', 225, 160)).toEqual({ lo: 7065, hi: 7105, width: 40 });
  });
});

describe('scale', () => {
  it('derives the floor size from two points and their distance', () => {
    const natural = { width: 2000, height: 1000 };
    expect(scaleFromPoints({ x: 0.1, y: 0.5 }, { x: 0.6, y: 0.5 }, natural, 25)).toEqual({ width_m: 50, height_m: 25 });
    // A diagonal: 300 x 400 px is 500 px.
    expect(scaleFromPoints({ x: 0, y: 0 }, { x: 0.3, y: 0.4 }, { width: 1000, height: 1000 }, 10)).toEqual({
      width_m: 20,
      height_m: 20,
    });
  });

  it('refuses points on top of each other or a distance that is not positive', () => {
    const natural = { width: 1000, height: 800 };
    expect(scaleFromPoints({ x: 0.5, y: 0.5 }, { x: 0.5, y: 0.5 }, natural, 10)).toBeNull();
    expect(scaleFromPoints({ x: 0, y: 0 }, { x: 1, y: 0 }, natural, 0)).toBeNull();
  });

  it('reads the floor scale, taking the height from the image when none is stored', () => {
    expect(floorScale({ width_m: 50, height_m: 30 }, null)).toEqual({ widthM: 50, heightM: 30 });
    expect(floorScale({ width_m: 50, height_m: null }, { width: 2000, height: 1000 })).toEqual({ widthM: 50, heightM: 25 });
    expect(floorScale({ width_m: 50, height_m: null }, null)).toBeNull();
    expect(floorScale({ width_m: null, height_m: 30 }, { width: 10, height: 10 })).toBeNull();
    expect(floorScale(null, null)).toBeNull();
    expect(metersPerPixel(50, 2000)).toBe(0.025);
    expect(distanceM({ x: 0, y: 0 }, { x: 0.6, y: 0.8 }, { widthM: 10, heightM: 10 })).toBeCloseTo(10, 9);
  });
});

describe('bandEmitters', () => {
  it('takes placed APs with the band on, and the power planned, else read, else the default', () => {
    const planned = ap(0.1, 0.1, [radio('5', 36, 20, 12)]);
    const read = ap(0.2, 0.2, [radio('5', null, 40, null)], { observed: [radio('5', 44, 40, 9)] });
    const none = ap(0.3, 0.3, [radio('5', null, null, null)]);
    const off = ap(0.4, 0.4, [radio('5', 36, 20, 12, false)]);
    const tray = ap(null, null, [radio('5', 36, 20, 12)]);
    const emitters = bandEmitters([planned, read, none, off, tray], '5');
    expect(emitters.map((e) => e.ap.id)).toEqual([planned.id, read.id, none.id]);
    expect(emitters.map((e) => e.txDbm)).toEqual([12, 9, DEFAULT_TX_DBM]);
    expect(emitters[0].fMHz).toBe(5180);
    expect(emitters[1].fMHz).toBe(BAND_DEFAULT_MHZ['5']);
  });
});

describe('coverageGrid', () => {
  it('holds the strongest modeled signal per cell', () => {
    const scale = { widthM: 10, heightM: 10 };
    const center = ap(0.5, 0.5, [radio('5', null, 20, 20)]);
    const emitters = bandEmitters([center], '5');
    const grid = coverageGrid(emitters, { cols: 10, rows: 10, scale, n: 3 });
    const model = { txDbm: 20, fMHz: BAND_DEFAULT_MHZ['5'], n: 3 };
    // Cell (4,4) is 0.7 m away: counted as 1 m.
    expect(grid[4 * 10 + 4]).toBeCloseTo(rssiAt(1, model), 4);
    // Corner cell (0,0), centered at (0.5, 0.5) m: 6.36 m away.
    expect(grid[0]).toBeCloseTo(rssiAt(Math.hypot(4.5, 4.5), model), 4);

    const corner = ap(0, 0, [radio('5', null, 20, 20)]);
    const both = coverageGrid(bandEmitters([center, corner], '5'), { cols: 10, rows: 10, scale, n: 3 });
    expect(both[0]).toBeGreaterThan(grid[0]);
    expect(both[99]).toBeCloseTo(grid[99], 4);
  });

  it('is empty without transmitting APs', () => {
    const grid = coverageGrid([], { cols: 2, rows: 2, scale: { widthM: 1, heightM: 1 }, n: 3 });
    expect([...grid]).toEqual([-Infinity, -Infinity, -Infinity, -Infinity]);
  });

  it('sorts a signal into its color band', () => {
    expect(coverageBandIndex(-50)).toBe(0);
    expect(coverageBandIndex(-60)).toBe(0);
    expect(coverageBandIndex(-61)).toBe(1);
    expect(coverageBandIndex(-67)).toBe(1);
    expect(coverageBandIndex(-70)).toBe(2);
    expect(coverageBandIndex(-75)).toBe(3);
    expect(coverageBandIndex(-75.5)).toBe(-1);
    expect(coverageBandIndex(-Infinity)).toBe(-1);
  });

  it('colors the bands from theme tokens', () => {
    expect(coverageCssColor(['--success'])).toBe('var(--success)');
    expect(coverageCssColor(['--success', '--warning'])).toBe('color-mix(in srgb, var(--success), var(--warning))');
    const read = (name: string) => ({ '--success': '#00ff00', '--warning': '#ff0000' })[name] ?? '';
    expect(coverageCanvasColor(['--success'], read)).toBe('#00ff00');
    expect(coverageCanvasColor(['--success', '--warning'], read)).toBe('#808000');
    expect(coverageFillColors(read)[0]).toBe(`rgba(0,255,0,${COVERAGE_FILL_ALPHA})`);
  });
});

describe('paintCoverage', () => {
  const scale = { widthM: 10, heightM: 10 };
  const colors = ['band-0', 'band-1', 'band-2', 'band-3'];

  function paint(emitters: ReturnType<typeof bandEmitters>, box: { x: number; y: number; width: number; height: number }) {
    const cells: { x: number; y: number; w: number; h: number; color: string }[] = [];
    const ctx = {
      fillStyle: '' as CanvasRenderingContext2D['fillStyle'],
      fillRect(x: number, y: number, w: number, h: number) {
        cells.push({ x, y, w, h, color: String(this.fillStyle) });
      },
    };
    paintCoverage(ctx, emitters, { ...box, cellPx: 7, scale, n: 3, colors });
    return cells;
  }

  it('tiles the box with whole-pixel cells that neither overlap nor leave gaps', () => {
    // Strong enough to cover the whole 10 m floor.
    const emitters = bandEmitters([ap(0.5, 0.5, [radio('5', null, 20, 30)])], '5');
    const cells = paint(emitters, { x: 40, y: 25, width: 101, height: 53 });
    expect(cells.length).toBe(Math.ceil(101 / 7) * Math.ceil(53 / 7));
    for (const c of cells) {
      expect([c.x, c.y, c.w, c.h].every(Number.isInteger)).toBe(true);
      expect(c.x).toBeGreaterThanOrEqual(40);
      expect(c.y).toBeGreaterThanOrEqual(25);
      expect(c.x + c.w).toBeLessThanOrEqual(141);
      expect(c.y + c.h).toBeLessThanOrEqual(78);
    }
    expect(cells.reduce((sum, c) => sum + c.w * c.h, 0)).toBe(101 * 53);
    // The middle is the strongest band.
    expect(cells.find((c) => c.x <= 90 && c.x + c.w > 90 && c.y <= 51 && c.y + c.h > 51)?.color).toBe('band-0');
  });

  it('paints nothing without transmitting APs or below the weakest band', () => {
    expect(paint([], { x: 0, y: 0, width: 50, height: 50 })).toEqual([]);
    const weak = bandEmitters([ap(0, 0, [radio('5', null, 20, 0)])], '5');
    const cells = paint(weak, { x: 0, y: 0, width: 70, height: 70 });
    expect(cells.length).toBeGreaterThan(0);
    expect(cells.length).toBeLessThan(100);
  });
});

describe('findConflicts', () => {
  const scale = { widthM: 50, heightM: 25 };

  it('flags overlapping channels of APs that hear each other above -82 dBm', () => {
    const a = ap(0.1, 0.5, [radio('5', 36, 20, 5)]);
    const near = ap(0.3, 0.5, [radio('5', 36, 20, 5)]); // 10 m away
    const far = ap(0.95, 0.5, [radio('5', 36, 20, 5)]); // 42.5 m from a, 32.5 m from near
    const conflicts = findConflicts([a, near, far], '5', { scale, n: 3 });
    expect(conflicts.map((c) => [c.a.id, c.b.id])).toEqual([[a.id, near.id]]);
    expect(conflicts[0].aAtB).toBeGreaterThan(CONFLICT_THRESHOLD_DBM);
    expect(conflicts[0].bAtA).toBeGreaterThan(CONFLICT_THRESHOLD_DBM);
  });

  it('needs the spans to overlap, bonded blocks included', () => {
    const a = ap(0.1, 0.5, [radio('5', 36, 20, 10)]);
    const b = ap(0.2, 0.5, [radio('5', 40, 20, 10)]);
    expect(findConflicts([a, b], '5', { scale, n: 3 })).toEqual([]);
    const wide = ap(0.1, 0.5, [radio('5', 36, 80, 10)]);
    expect(findConflicts([wide, b], '5', { scale, n: 3 })).toHaveLength(1);
  });

  it('needs each AP to hear the other', () => {
    const loud = ap(0.1, 0.5, [radio('5', 36, 20, 25)]);
    const quiet = ap(0.8, 0.5, [radio('5', 36, 20, 0)]); // 35 m away
    expect(findConflicts([loud, quiet], '5', { scale, n: 3 })).toEqual([]);
  });

  it('without a scale flags only APs on the same channel', () => {
    const a = ap(0.1, 0.5, [radio('5', 36, 80, 5)]);
    const same = ap(0.9, 0.5, [radio('5', 36, 20, 5)]);
    const overlapping = ap(0.5, 0.5, [radio('5', 40, 20, 5)]);
    const conflicts = findConflicts([a, same, overlapping], '5', { scale: null, n: 3 });
    expect(conflicts.map((c) => [c.a.id, c.b.id])).toEqual([[a.id, same.id]]);
    expect(conflicts[0].aAtB).toBeNull();
  });

  it('leaves out automatic channels, radios that are off and APs not placed', () => {
    const a = ap(0.1, 0.5, [radio('2.4', 6, 20, 10)]);
    const auto = ap(0.12, 0.5, [radio('2.4', null, 20, 10)]);
    const off = ap(0.14, 0.5, [radio('2.4', 6, 20, 10, false)]);
    const tray = ap(null, null, [radio('2.4', 6, 20, 10)]);
    expect(findConflicts([a, auto, off, tray], '2.4', { scale, n: 3 })).toEqual([]);
    expect(findConflicts([a, auto, off, tray], '2.4', { scale: null, n: 3 })).toEqual([]);
  });
});

/** OKLab coordinates x 100 of an sRGB color. */
function oklab(rgb: readonly number[]): number[] {
  const [r, g, b] = rgb.map((v) => (v / 255 <= 0.04045 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4));
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [
    100 * (0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s),
    100 * (1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s),
    100 * (0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s),
  ];
}

function oklabDistance(a: readonly number[], b: readonly number[]): number {
  const [p, q] = [oklab(a), oklab(b)];
  return Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
}

describe('channelColors', () => {
  it('gives each planned channel a palette color in channel order', () => {
    const aps = [
      ap(0.1, 0.1, [radio('5', 149, 20, 10)]),
      ap(0.2, 0.2, [radio('5', 36, 20, 10)]),
      ap(0.3, 0.3, [radio('5', 36, 20, 10)]),
      ap(0.4, 0.4, [radio('5', null, 20, 10)]),
    ];
    const colors = channelColors(aps, '5', ['var(--info)', 'var(--success)']);
    expect([...colors]).toEqual([
      [36, 'var(--info)'],
      [149, 'var(--success)'],
    ]);
  });

  it.each(Object.entries(VALID_CHANNELS) as [ApBand, readonly number[]][])(
    'gives every channel of the %s GHz band a color of its own',
    (band, channels) => {
      const aps = channels.map((ch) => ap(0.5, 0.5, [radio(band, ch, 20, 10)]));
      const colors = channelColors(aps, band, CHANNEL_COLORS);
      expect([...colors.keys()]).toEqual(channels);
      expect(new Set(colors.values()).size).toBe(channels.length);
    },
  );

  it('keeps its colors visibly apart', () => {
    const rgb = CHANNEL_COLORS.map((color) => parseRgb(color));
    expect(rgb).not.toContain(null);
    const colors = rgb as [number, number, number][];
    // OKLab distance x 100: the theme's series colors came as close as 4.
    const closest = (count: number) =>
      Math.min(
        ...colors.slice(0, count).flatMap((a, i) => colors.slice(0, i).map((b) => oklabDistance(a, b))),
      );
    expect(closest(14)).toBeGreaterThan(15); // the 2.4 GHz band
    expect(closest(28)).toBeGreaterThan(11); // the 5 GHz band
    expect(closest(colors.length)).toBeGreaterThan(8); // the 6 GHz band
  });
});
