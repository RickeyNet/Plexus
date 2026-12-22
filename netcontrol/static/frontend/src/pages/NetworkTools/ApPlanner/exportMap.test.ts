import { describe, expect, it } from 'vitest';

import type { ApPlacement } from '@/api/apPlanner';

import {
  drawMap,
  EXPORT_MAX_EDGE,
  EXPORT_MIN_EDGE,
  exportImageSize,
  fitText,
  type MapInput,
  type MapPalette,
  mapLayout,
  mapSheet,
  type MeasureText,
  wrapName,
  wrapPieces,
} from './exportMap';
import { COVERAGE_BANDS } from './planning';

// Text is 0.5 px wide per character per px of font size: enough to lay out.
const measure: MeasureText = (text, px) => text.length * px * 0.5;

const PALETTE: MapPalette = {
  status: (s) => `status-${s || 'unknown'}`,
  coverage: COVERAGE_BANDS.map((_, i) => `coverage-${i}`),
  channels: ['channel-a', 'channel-b', 'channel-c'],
  conflict: 'conflict',
  badge: 'badge',
  badgeText: 'badge-text',
  fontFamily: 'Test Sans',
};

function ap(id: number, name: string, x: number | null, channel: number | null, extra: Partial<ApPlacement> = {}): ApPlacement {
  return {
    id,
    floor_id: 3,
    org_ref: null,
    serial: null,
    name,
    vendor_name: name,
    name_state: 'same',
    model: 'MR46',
    mac: '',
    x_pct: x,
    y_pct: x === null ? null : 0.5,
    position_source: x === null ? null : 'manual',
    locked: false,
    needs_review: false,
    lat: null,
    lng: null,
    radios: [{ band: '5', enabled: true, channel, width_mhz: 20, power_dbm: 14 }],
    observed: [],
    observed_at: null,
    rf_profile: '',
    notes: '',
    status: 'online',
    clients: null,
    utilization: [],
    created_at: '2026-12-01T10:00:00',
    updated_at: '2026-12-01T10:00:00',
    ...extra,
  };
}

const APS = [
  ap(1, 'AP-Lobby-01', 0.25, 36),
  ap(2, 'AP-Hall-02-with-a-long-name', 0.75, 36, { status: 'offline', locked: true, needs_review: true }),
  ap(3, 'AP-Store-03', null, 40),
];

function input(extra: Partial<MapInput> = {}): MapInput {
  return {
    siteName: 'Example HQ',
    floor: { name: 'Level 1', width_m: 40, height_m: 20 },
    aps: APS,
    band: '5',
    view: 'pins',
    environment: 'office',
    imageSize: { width: 1600, height: 800 },
    date: new Date(2026, 11, 9, 10, 0, 0),
    palette: PALETTE,
    ...extra,
  };
}

interface Call {
  op: string;
  args: unknown[];
  fillStyle: unknown;
  strokeStyle: unknown;
  dash: number[];
}

/** A 2D context that records what is drawn, with the styles in force at each call. */
function fakeContext() {
  const calls: Call[] = [];
  const state = { fillStyle: '' as unknown, strokeStyle: '' as unknown, dash: [] as number[] };
  const record =
    (op: string) =>
    (...args: unknown[]) => {
      calls.push({ op, args, fillStyle: state.fillStyle, strokeStyle: state.strokeStyle, dash: state.dash });
    };
  const ctx = {
    get fillStyle() {
      return state.fillStyle;
    },
    set fillStyle(v: unknown) {
      state.fillStyle = v;
    },
    get strokeStyle() {
      return state.strokeStyle;
    },
    set strokeStyle(v: unknown) {
      state.strokeStyle = v;
    },
    lineWidth: 1,
    font: '',
    textAlign: 'left',
    textBaseline: 'alphabetic',
    setLineDash: (d: number[]) => {
      state.dash = d;
    },
    save: record('save'),
    restore: () => {
      calls.push({ op: 'restore', args: [], fillStyle: state.fillStyle, strokeStyle: state.strokeStyle, dash: state.dash });
      state.dash = [];
    },
    measureText: (text: string) => ({ width: text.length * 8 }),
    fillRect: record('fillRect'),
    strokeRect: record('strokeRect'),
    fillText: record('fillText'),
    drawImage: record('drawImage'),
    beginPath: record('beginPath'),
    arc: record('arc'),
    rect: record('rect'),
    roundRect: record('roundRect'),
    moveTo: record('moveTo'),
    lineTo: record('lineTo'),
    fill: record('fill'),
    stroke: record('stroke'),
  };
  return { ctx: ctx as unknown as CanvasRenderingContext2D, calls };
}

function draw(extra: Partial<MapInput> = {}) {
  const data = input(extra);
  const sheet = mapSheet(data);
  const layout = mapLayout(sheet, data.imageSize, measure);
  const { ctx, calls } = fakeContext();
  const image = { tag: 'floor-image' } as unknown as CanvasImageSource;
  drawMap(ctx, image, data, sheet, layout);
  const texts = calls.filter((c) => c.op === 'fillText').map((c) => String(c.args[0]));
  return { sheet, layout, calls, texts, image };
}

describe('exportImageSize', () => {
  it('scales the long edge of the natural size into 1600..4000 px', () => {
    expect(exportImageSize({ width: 800, height: 600 }, null)).toEqual({ width: EXPORT_MIN_EDGE, height: 1200 });
    expect(exportImageSize({ width: 6000, height: 3000 }, null)).toEqual({ width: EXPORT_MAX_EDGE, height: 2000 });
    expect(exportImageSize({ width: 2400, height: 1800 }, null)).toEqual({ width: 2400, height: 1800 });
  });

  it('takes the stored size when the image reports none (an SVG), else the server default', () => {
    expect(exportImageSize({ width: 0, height: 0 }, { width: 500, height: 1000 })).toEqual({ width: 800, height: 1600 });
    expect(exportImageSize(null, { width: 0, height: 0 })).toEqual({ width: 1600, height: 1067 });
  });
});

describe('text fitting', () => {
  it('cuts a line with an ellipsis and wraps pieces at the separator', () => {
    expect(fitText('Example HQ', 1000, 10, false, measure)).toBe('Example HQ');
    const cut = fitText('A very long floor name indeed', 60, 10, false, measure);
    expect(cut.endsWith('…')).toBe(true);
    expect(measure(cut, 10, false)).toBeLessThanOrEqual(60);
    expect(wrapPieces(['5 GHz', 'Pins view', 'No scale set'], ' · ', 100, 10, false, measure)).toEqual([
      '5 GHz · Pins view',
      'No scale set',
    ]);
  });

  it('wraps an AP name after a separator, or anywhere when it has none, and cuts nothing', () => {
    const width = (text: string) => text.length * 10;
    expect(wrapName('AP-Lobby-01', 200, width)).toEqual(['AP-Lobby-01']);
    expect(wrapName('HQ Building-North Floor-02_Conference', 180, width)).toEqual(['HQ Building-North', 'Floor-02_', 'Conference']);
    expect(wrapName('ABCDEFGHIJ', 40, width)).toEqual(['ABCD', 'EFGH', 'IJ']);
    const long = 'AP-'.repeat(66);
    const lines = wrapName(long, 320, width);
    expect(lines.join('')).toBe(long);
    for (const line of lines) expect(width(line)).toBeLessThanOrEqual(320);
  });
});

describe('mapSheet', () => {
  it('names the site, floor, band and view, and counts the APs placed and not', () => {
    const sheet = mapSheet(input({ view: 'channels' }));
    expect(sheet.title).toBe('Example HQ · Level 1');
    expect(sheet.details).toEqual([
      '5 GHz',
      'Channels view',
      'Environment: Office (n = 3.0)',
      'Scale: 40.0 × 20.0 m',
      '2 APs on the plan',
      '1 not placed (not drawn)',
      'Exported 2026-12-09',
    ]);
    expect(sheet.note).toBeNull();
  });

  it('draws Coverage without a scale as pins, with a note', () => {
    const sheet = mapSheet(input({ view: 'coverage', floor: { name: 'Level 1', width_m: null, height_m: null } }));
    expect(sheet.drawn).toBe('pins');
    expect(sheet.note).toContain("Coverage needs the floor's scale");
    expect(sheet.details).toContain('Coverage view');
    expect(sheet.details).toContain('No scale set');
    expect(sheet.legend.map((l) => l.kind)).toEqual(['ring', 'ring', 'ring', 'ring']);
    expect(sheet.details.join(' ')).not.toContain('Environment');
  });

  it('leaves the environment out of a Channels map without a scale (the model is not used)', () => {
    const sheet = mapSheet(input({ view: 'channels', floor: { name: 'Level 1', width_m: null, height_m: null } }));
    expect(sheet.drawn).toBe('channels');
    expect(sheet.details).toEqual(['5 GHz', 'Channels view', 'No scale set', '2 APs on the plan', '1 not placed (not drawn)', 'Exported 2026-12-09']);
  });

  it('gives each view its legend', () => {
    expect(mapSheet(input()).legend.map((l) => [l.label, l.color])).toEqual([
      ['Online', 'status-online'],
      ['Offline', 'status-offline'],
      ['Alerting', 'status-alerting'],
      ['Unknown, dormant or planned', 'status-unknown'],
    ]);
    const coverage = mapSheet(input({ view: 'coverage' }));
    expect(coverage.legend.map((l) => l.label)).toEqual(COVERAGE_BANDS.map((b) => b.label));
    expect(coverage.legendNote).toContain('log-distance model (Office, n = 3.0');
    const channels = mapSheet(input({ view: 'channels' }));
    expect(channels.legend).toEqual([
      { kind: 'dot', color: 'channel-a', label: 'ch 36' },
      { kind: 'dot', color: 'channel-b', label: 'ch 40' },
      { kind: 'line', color: 'conflict', label: 'Channel conflict' },
    ]);
    expect(channels.conflicts).toHaveLength(1);
  });
});

describe('mapLayout', () => {
  it('stacks the header, the drawing and the legend inside the page', () => {
    const sheet = mapSheet(input({ view: 'coverage' }));
    const layout = mapLayout(sheet, { width: 1600, height: 800 }, measure);
    const { image } = layout;
    expect(layout.width).toBe(1600 + 2 * layout.margin);
    expect(image).toEqual({ x: layout.margin, y: image.y, w: 1600, h: 800 });
    const header = layout.texts.filter((t) => t.y < image.y);
    expect(header[0]).toMatchObject({ text: 'Example HQ · Level 1', bold: true });
    expect(layout.legend).toHaveLength(COVERAGE_BANDS.length);
    for (const { swatch, text } of layout.legend) {
      expect(swatch.y).toBeGreaterThan(image.y + image.h);
      expect(text.x + measure(text.text, text.px, false)).toBeLessThanOrEqual(layout.margin + 1600);
    }
    const note = layout.texts.at(-1);
    expect(note?.y).toBeGreaterThan(image.y + image.h);
    expect(layout.height).toBeGreaterThan((note?.y ?? 0) + (note?.px ?? 0));
    for (const t of layout.texts) expect(t.x + measure(t.text, t.px, t.bold)).toBeLessThanOrEqual(layout.margin + 1600);
  });

  it('scales the type and markers with the drawing', () => {
    const sheet = mapSheet(input());
    const small = mapLayout(sheet, { width: 1600, height: 800 }, measure);
    const large = mapLayout(sheet, { width: 3200, height: 1600 }, measure);
    expect(large.unit).toBe(2 * small.unit);
    expect(large.margin).toBe(2 * small.margin);
    expect(large.marker.radius).toBe(2 * small.marker.radius);
    expect(large.texts[0].px).toBe(2 * small.texts[0].px);
  });

  it('wraps the header on a narrow drawing instead of running off the page', () => {
    const sheet = mapSheet(input({ view: 'channels' }));
    const layout = mapLayout(sheet, { width: 600, height: 1600 }, measure);
    const muted = layout.texts.filter((t) => t.muted && t.y < layout.image.y);
    expect(muted.length).toBeGreaterThan(1);
    for (const t of layout.texts) expect(t.x + measure(t.text, t.px, t.bold)).toBeLessThanOrEqual(layout.margin + 600);
  });
});

describe('drawMap', () => {
  it('draws one marker and one name per placed AP, none for an AP not placed', () => {
    const { calls, texts, layout } = draw();
    const dots = calls.filter((c) => c.op === 'arc' && c.args[2] === layout.marker.radius);
    expect(dots).toHaveLength(2);
    // Where the screen has them: 0..1 of the drawing.
    expect(dots[0].args.slice(0, 2)).toEqual([layout.image.x + 0.25 * 1600, layout.image.y + 0.5 * 800]);
    expect(texts).toContain('AP-Lobby-01');
    expect(texts).toContain('AP-Hall-02-with-a-long-name');
    expect(texts.some((t) => t.startsWith('AP-Store'))).toBe(false);
    // The channel badge of each placed AP, in the band's planned channel.
    expect(calls.filter((c) => c.op === 'roundRect')).toHaveLength(2);
    expect(texts.filter((t) => t === '36')).toHaveLength(2);
    // Status rings: the AP's status color.
    const strokes = calls.filter((c) => c.op === 'stroke').map((c) => c.strokeStyle);
    expect(strokes).toEqual(expect.arrayContaining(['status-online', 'status-offline']));
  });

  it('marks an AP whose radio is off, and leaves one on an automatic channel bare', () => {
    const radio = { band: '5' as const, enabled: true, channel: null, width_mhz: null, power_dbm: null };
    const aps = [
      ap(1, 'AP-Auto-01', 0.25, null, { radios: [radio] }),
      ap(2, 'AP-Off-02', 0.75, null, { radios: [{ ...radio, enabled: false, channel: 36 }] }),
    ];
    const { calls, texts, sheet } = draw({ aps });
    expect(texts.filter((t) => t === 'off')).toHaveLength(1);
    expect(texts).not.toContain('36');
    const badges = calls.filter((c) => c.op === 'roundRect');
    expect(badges).toHaveLength(1);
    expect(sheet.legendNote).toContain('"off" a radio that is off');
    expect(mapSheet(input({ aps, view: 'channels' })).legendNote).toContain('"off" by an AP: its planned 5 GHz radio is off.');
    expect(mapSheet(input({ view: 'channels' })).legendNote).not.toContain('"off"');
  });

  it('draws a long name in full, on lines inside the page, above an AP at the bottom edge', () => {
    const name = `AP-${'Conference-Room-'.repeat(6)}End`;
    const { calls, layout } = draw({ aps: [ap(1, name, 0.01, 36, { y_pct: 1 })] });
    const lines = calls.filter((c) => c.op === 'fillText' && c.args[1] !== layout.margin && name.includes(String(c.args[0])) && String(c.args[0]).length > 3);
    expect(lines.length).toBeGreaterThan(1);
    expect(lines.map((c) => c.args[0]).join('')).toBe(name);
    for (const line of lines) {
      const width = String(line.args[0]).length * 8;
      expect((line.args[1] as number) - width / 2).toBeGreaterThanOrEqual(0);
      expect(line.args[2]).toBeLessThan(layout.image.y + layout.image.h);
    }
  });

  it('puts the site, floor, band and view in the header, over the drawing', () => {
    const { texts, calls, image, layout } = draw({ view: 'channels' });
    expect(texts[0]).toBe('Example HQ · Level 1');
    expect(texts[1]).toContain('5 GHz · Channels view');
    expect(calls.find((c) => c.op === 'drawImage')?.args).toEqual([image, layout.image.x, layout.image.y, 1600, 800]);
    // A white page first, whatever the theme.
    expect(calls[0]).toMatchObject({ op: 'fillRect', fillStyle: '#ffffff', args: [0, 0, layout.width, layout.height] });
  });

  it('paints coverage cells only in the Coverage view of a floor with a scale', () => {
    const cells = (extra: Partial<MapInput>) =>
      draw(extra).calls.filter((c) => c.op === 'fillRect' && String(c.fillStyle).startsWith('coverage-') && c.args[2] !== 22);
    const { layout } = draw({ view: 'coverage' });
    const covered = cells({ view: 'coverage' });
    expect(covered.length).toBeGreaterThan(100);
    for (const c of covered) {
      const [x, y] = c.args as number[];
      expect(x).toBeGreaterThanOrEqual(layout.image.x);
      expect(y).toBeGreaterThanOrEqual(layout.image.y);
    }
    expect(cells({ view: 'pins' })).toHaveLength(0);
    expect(cells({ view: 'channels' })).toHaveLength(0);
    expect(cells({ view: 'coverage', floor: { name: 'Level 1', width_m: null, height_m: null } })).toHaveLength(0);
  });

  it('draws the conflict lines and channel fills only in the Channels view', () => {
    const channels = draw({ view: 'channels' });
    const dashed = channels.calls.filter((c) => c.op === 'lineTo' && c.dash.length > 0 && c.strokeStyle === 'conflict');
    // The conflict between AP 1 and AP 2, and the legend's sample line.
    expect(dashed).toHaveLength(2);
    const fills = channels.calls.filter((c) => c.op === 'fill').map((c) => c.fillStyle);
    expect(fills.filter((f) => f === 'channel-a').length).toBeGreaterThanOrEqual(2);

    const pins = draw({ view: 'pins' });
    expect(pins.calls.filter((c) => c.op === 'lineTo' && c.dash.length > 0)).toHaveLength(0);
    expect(pins.calls.filter((c) => c.op === 'fill').map((c) => c.fillStyle)).not.toContain('channel-a');
  });
});
