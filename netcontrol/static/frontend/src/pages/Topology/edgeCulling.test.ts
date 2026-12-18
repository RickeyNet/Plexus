import type { Network } from 'vis-network/standalone';
import visPackage from 'vis-network/package.json';
import { describe, expect, it } from 'vitest';

import appPackage from '../../../package.json';
import { VIS_NETWORK_VERSION, cullOffscreenEdges, edgeInView, type DrawnEdge, type ViewBox } from './edgeCulling';

const VIEW: ViewBox = { left: 0, top: 0, right: 1000, bottom: 500 };

function edge(from: { x?: number; y?: number } | undefined, to: { x?: number; y?: number } | undefined, extra: Partial<DrawnEdge> = {}) {
  const drawn: string[] = [];
  const e: DrawnEdge & { drawn: string[] } = {
    connected: true,
    from,
    to,
    drawn,
    draw: () => drawn.push('line'),
    drawArrows: () => drawn.push('arrows'),
    ...extra,
  };
  return e;
}

describe('edgeInView', () => {
  it('keeps a link with an end in view', () => {
    expect(edgeInView(edge({ x: 500, y: 250 }, { x: 5000, y: 5000 }), VIEW)).toBe(true);
  });

  it('keeps a link that crosses the view with both ends outside', () => {
    expect(edgeInView(edge({ x: -800, y: 250 }, { x: 1800, y: 250 }), VIEW)).toBe(true);
  });

  it('drops a short link far from the view', () => {
    expect(edgeInView(edge({ x: 3000, y: 3000 }, { x: 3100, y: 3200 }), VIEW)).toBe(false);
    expect(edgeInView(edge({ x: -3000, y: 100 }, { x: -2900, y: 120 }), VIEW)).toBe(false);
  });

  it('keeps a link whose bow can reach into the view', () => {
    // Both ends 200 below the view; a curve between them can bow up to half its span.
    expect(edgeInView(edge({ x: 0, y: 700 }, { x: 1000, y: 700 }), VIEW)).toBe(true);
    // The same span far enough away is out.
    expect(edgeInView(edge({ x: 0, y: 1100 }, { x: 1000, y: 1100 }), VIEW)).toBe(false);
  });

  it('keeps a link whose wide label at its middle can reach into the view', () => {
    const a = { x: 1100, y: 250 };
    const b = { x: 1100, y: 260 };
    expect(edgeInView(edge(a, b), VIEW)).toBe(false);
    expect(edgeInView(edge(a, b, { labelModule: { size: { width: 300 } } }), VIEW)).toBe(true);
  });

  it('pads a self-loop by its circle', () => {
    const n = { x: 1070, y: 250 };
    expect(edgeInView(edge(n, { x: 1070, y: 250 }), VIEW)).toBe(false);
    expect(edgeInView(edge(n, n), VIEW)).toBe(true);
  });

  it('keeps a link whose ends are not placed yet', () => {
    expect(edgeInView(edge(undefined, { x: 9000, y: 9000 }), VIEW)).toBe(true);
    expect(edgeInView(edge({ x: Number.NaN, y: 0 }, { x: 9000, y: 9000 }), VIEW)).toBe(true);
  });
});

// A stand-in for the vis-network internals the patch reads: a 1000x500 canvas
// at scale 1 whose view starts at canvas (offsetX, 0).
function fakeNetwork(edges: Record<string, DrawnEdge>) {
  const original = { edges: 0, arrows: 0 };
  const net = {
    offsetX: 0,
    renderer: {
      _drawEdges: (_ctx: CanvasRenderingContext2D) => { original.edges++; },
      _drawArrows: (_ctx: CanvasRenderingContext2D) => { original.arrows++; },
    },
    body: { edges, edgeIndices: Object.keys(edges) },
    canvas: {
      frame: { canvas: { clientWidth: 1000, clientHeight: 500 } },
      DOMtoCanvas: (p: { x: number; y: number }) => ({ x: p.x + net.offsetX, y: p.y }),
    },
  };
  return { net, original, network: net as unknown as Network };
}

describe('cullOffscreenEdges', () => {
  const ctx = {} as CanvasRenderingContext2D;

  it('draws the lines and arrows of connected links in view only, in order', () => {
    const near = edge({ x: 100, y: 100 }, { x: 200, y: 200 });
    const far = edge({ x: 5000, y: 100 }, { x: 5100, y: 200 });
    const loose = edge({ x: 150, y: 150 }, { x: 160, y: 160 }, { connected: false });
    const { net, original, network } = fakeNetwork({ near, far, loose });
    expect(cullOffscreenEdges(network)).toBe(true);
    net.renderer._drawEdges(ctx);
    net.renderer._drawArrows(ctx);
    expect(near.drawn).toEqual(['line', 'arrows']);
    expect(far.drawn).toEqual([]);
    expect(loose.drawn).toEqual([]);
    expect(original).toEqual({ edges: 0, arrows: 0 });
  });

  it('reads the view on every frame, so a pan brings links back', () => {
    const far = edge({ x: 5000, y: 100 }, { x: 5100, y: 200 });
    const { net, network } = fakeNetwork({ far });
    cullOffscreenEdges(network);
    net.renderer._drawEdges(ctx);
    expect(far.drawn).toEqual([]);
    net.offsetX = 4500;
    net.renderer._drawEdges(ctx);
    expect(far.drawn).toEqual(['line']);
  });

  it('leaves an instance without the expected renderer alone', () => {
    expect(cullOffscreenEdges({} as Network)).toBe(false);
    const { net, network } = fakeNetwork({});
    const before = net.renderer._drawArrows;
    (net.renderer as { _drawEdges?: unknown })._drawEdges = undefined;
    expect(cullOffscreenEdges(network)).toBe(false);
    expect(net.renderer._drawArrows).toBe(before);
  });
});

describe('the vis-network the patch was written for', () => {
  it('is pinned to one exact version, the one installed', () => {
    expect(appPackage.dependencies['vis-network']).toBe(VIS_NETWORK_VERSION);
    expect(visPackage.version).toBe(VIS_NETWORK_VERSION);
  });

  it('still draws links through the two renderer loops the patch replaces', () => {
    // The file `vis-network/standalone` resolves to in the browser build.
    const files = Object.values(
      import.meta.glob<string>('../../../node_modules/vis-network/standalone/esm/vis-network.mjs', {
        query: '?raw',
        import: 'default',
        eager: true,
      }),
    );
    expect(files).toHaveLength(1);
    const source = files[0];
    expect(source).toContain('this.renderer = new CanvasRenderer(');
    expect(source).toMatch(/_drawEdges\(ctx\) \{\s+const edges = this\.body\.edges;\s+const edgeIndices = this\.body\.edgeIndices;/);
    expect(source).toMatch(/_drawArrows\(ctx\) \{\s+const edges = this\.body\.edges;\s+const edgeIndices = this\.body\.edgeIndices;/);
    expect(source).toContain('this._drawEdges(ctx);');
    expect(source).toContain('this._drawArrows(ctx);');
    expect(source).toMatch(/DOMtoCanvas\(pos\) \{/);
  });
});
