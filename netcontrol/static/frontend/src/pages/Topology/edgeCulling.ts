/**
 * Draw only the links in view. vis-network skips nodes outside the view but
 * walks every link on every frame, working out its style and curve; on a map
 * of thousands of devices that is most of a frame even when a few dozen links
 * are on screen. This replaces the renderer's link loops on one instance with
 * the same loops behind a view test, as the HTML export does.
 *
 * It patches `_drawEdges` and `_drawArrows`, private methods of vis-network's
 * renderer, as written in VIS_NETWORK_VERSION: package.json pins that version
 * and edgeCulling.test.ts checks the installed copy still has those loops.
 */
import type { Network } from 'vis-network/standalone';

/** The vis-network version the patched loops were copied from. */
export const VIS_NETWORK_VERSION = '10.1.7';

// Screen pixels around the view, as vis-network's own node test.
const VIEW_MARGIN_PX = 20;
// Canvas units around a link for its width, glow, a self-loop and the label's height.
const LINK_PAD = 40;

export interface ViewBox {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

interface Point {
  x?: number;
  y?: number;
}

/** The parts of a vis-network edge the view test and the loops read. */
export interface DrawnEdge {
  connected: boolean;
  from?: Point;
  to?: Point;
  labelModule?: { size?: { width?: number } };
  options?: { selfReference?: { size?: number } };
  draw(ctx: CanvasRenderingContext2D): void;
  drawArrows(ctx: CanvasRenderingContext2D): void;
}

interface Renderer {
  _drawEdges(ctx: CanvasRenderingContext2D): void;
  _drawArrows(ctx: CanvasRenderingContext2D): void;
}

interface NetworkInternals {
  renderer?: Partial<Renderer>;
  body?: { edges: Record<string, DrawnEdge>; edgeIndices: (string | number)[] };
  canvas?: {
    frame: { canvas: { clientWidth: number; clientHeight: number } };
    DOMtoCanvas(pos: { x: number; y: number }): { x: number; y: number };
  };
}

/**
 * Whether any of `edge` can show in `view`: the box of its two ends, padded
 * by half its span for the curve (a bow never leaves that), by half its label
 * width for the label at its middle, and by LINK_PAD. An edge whose ends have
 * no position yet counts as in view.
 */
export function edgeInView(edge: DrawnEdge, view: ViewBox): boolean {
  const a = edge.from;
  const b = edge.to;
  if (!a || !b) return true;
  const ax = a.x, ay = a.y, bx = b.x, by = b.y;
  if (
    typeof ax !== 'number' || typeof ay !== 'number' || typeof bx !== 'number' || typeof by !== 'number'
    || !Number.isFinite(ax + ay + bx + by)
  ) return true;
  const label = edge.labelModule?.size?.width ?? 0;
  const loop = a === b ? 2 * (edge.options?.selfReference?.size ?? 20) : 0;
  const pad = 0.5 * (Math.abs(ax - bx) + Math.abs(ay - by)) + label / 2 + loop + LINK_PAD;
  return !(
    Math.max(ax, bx) + pad < view.left
    || Math.min(ax, bx) - pad > view.right
    || Math.max(ay, by) + pad < view.top
    || Math.min(ay, by) - pad > view.bottom
  );
}

/**
 * Make `network` draw only the links in view. Returns false and changes
 * nothing when the instance does not have the renderer this was written for.
 */
export function cullOffscreenEdges(network: Network): boolean {
  const net = network as unknown as NetworkInternals;
  const renderer = net.renderer;
  const body = net.body;
  const canvas = net.canvas;
  if (
    !renderer || !body || !canvas
    || typeof renderer._drawEdges !== 'function' || typeof renderer._drawArrows !== 'function'
  ) return false;

  const view = (): ViewBox => {
    const el = canvas.frame.canvas;
    const a = canvas.DOMtoCanvas({ x: -VIEW_MARGIN_PX, y: -VIEW_MARGIN_PX });
    const b = canvas.DOMtoCanvas({ x: el.clientWidth + VIEW_MARGIN_PX, y: el.clientHeight + VIEW_MARGIN_PX });
    return { left: a.x, top: a.y, right: b.x, bottom: b.y };
  };
  const loop = (draw: (edge: DrawnEdge, ctx: CanvasRenderingContext2D) => void) =>
    (ctx: CanvasRenderingContext2D) => {
      const box = view();
      const { edges, edgeIndices } = body;
      for (let i = 0; i < edgeIndices.length; i++) {
        const edge = edges[edgeIndices[i]];
        if (edge.connected === true && edgeInView(edge, box)) draw(edge, ctx);
      }
    };
  renderer._drawEdges = loop((edge, ctx) => edge.draw(ctx));
  renderer._drawArrows = loop((edge, ctx) => edge.drawArrows(ctx));
  return true;
}
