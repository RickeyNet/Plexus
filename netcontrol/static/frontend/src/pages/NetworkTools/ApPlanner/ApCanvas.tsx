import {
  type ButtonHTMLAttributes,
  type CSSProperties,
  type KeyboardEvent,
  type PointerEvent,
  useEffect,
  useRef,
  useState,
} from 'react';

import type { ApBand, ApPlacement } from '@/api/apPlanner';
import { floorImageUrl, type GeoFloor } from '@/api/floorPlan';
import { clamp01, pointToPct, useFloorImageCacheKey } from '@/lib/floorImage';
import { statusColor } from '@/pages/FloorPlan/statusColor';

import { CoverageCanvas } from './CoverageCanvas';
import {
  AP_DRAG_TYPE,
  ARROW_DIRECTIONS,
  DRAG_THRESHOLD_PX,
  NUDGE_STEP,
  NUDGE_STEP_LARGE,
  type PlannerView,
} from './plannerState';
import type { ChannelConflict, Emitter, FloorScale, ImageSize, Point } from './planning';
import { apStatusText, apTooltip, BAND_LABELS, radioMark } from './radios';

interface Props {
  floor: GeoFloor;
  aps: readonly ApPlacement[];
  band: ApBand;
  view: PlannerView;
  scale: FloorScale | null;
  /** Path-loss exponent of the chosen environment. */
  n: number;
  emitters: readonly Emitter[];
  conflicts: readonly ChannelConflict[];
  /** Planned channel -> color, for the channel view. */
  channelFill: ReadonlyMap<number, string>;
  selectedId: number | null;
  canWrite: boolean;
  /** A click on the plan picks a point (add, place, scale) instead of selecting. */
  picking: boolean;
  scalePoints: readonly Point[];
  onSelect: (apId: number | null) => void;
  /** Saves a dragged or nudged AP's position; resolves once saved (or failed). */
  onMove: (ap: ApPlacement, pos: Point) => Promise<unknown>;
  onPick: (pos: Point) => void;
  onDropAp: (apId: number, pos: Point) => void;
  onDelete: (ap: ApPlacement) => void;
  onImageLoad: (natural: ImageSize) => void;
}

type IconHandlers = Pick<
  ButtonHTMLAttributes<HTMLButtonElement>,
  'onPointerDown' | 'onPointerMove' | 'onPointerUp' | 'onPointerCancel' | 'onClick' | 'onKeyDown' | 'onKeyUp'
>;

interface Moving {
  id: number;
  x: number;
  y: number;
}

/**
 * The floor image with the AP layer: an icon per placed AP (drag or arrow
 * keys to move it when the user may write; Enter opens its editor, Delete
 * asks to delete it), the coverage estimate or the conflict lines of the
 * chosen view, and the scale points while the scale is being set. Positions
 * are 0..1 of the displayed image, as on Floor Plans.
 */
export function ApCanvas({
  floor,
  aps,
  band,
  view,
  scale,
  n,
  emitters,
  conflicts,
  channelFill,
  selectedId,
  canWrite,
  picking,
  scalePoints,
  onSelect,
  onMove,
  onPick,
  onDropAp,
  onDelete,
  onImageLoad,
}: Props) {
  const imgRef = useRef<HTMLImageElement | null>(null);
  const cacheKey = useFloorImageCacheKey(floor.id, floor.image_filename);
  const [shown, setShown] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const [moving, setMoving] = useState<Moving | null>(null);
  // The press on an AP that may become a drag; a click right after a drag is not a selection.
  const pressRef = useRef<{ id: number; x: number; y: number; dragging: boolean } | null>(null);
  const suppressClickRef = useRef(false);

  // Track the displayed size, which the coverage canvas is drawn at.
  useEffect(() => {
    const img = imgRef.current;
    if (!img || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => setShown({ w: img.clientWidth, h: img.clientHeight }));
    observer.observe(img);
    return () => observer.disconnect();
  }, [floor.id]);

  const pctAt = (clientX: number, clientY: number): Point => {
    const img = imgRef.current;
    return img ? pointToPct(clientX, clientY, img.getBoundingClientRect()) : { x: 0, y: 0 };
  };

  const persist = (ap: ApPlacement, pos: Point) => {
    setMoving({ id: ap.id, ...pos });
    void onMove(ap, pos).finally(() =>
      setMoving((m) => (m && m.id === ap.id && m.x === pos.x && m.y === pos.y ? null : m)),
    );
  };

  const positionOf = (ap: ApPlacement): Point | null => {
    if (moving && moving.id === ap.id) return moving;
    if (ap.x_pct == null || ap.y_pct == null) return null;
    return { x: ap.x_pct, y: ap.y_pct };
  };

  const placed = aps.filter((ap) => ap.x_pct != null && ap.y_pct != null);

  const iconHandlers = (ap: ApPlacement): IconHandlers => ({
    onPointerDown: (e: PointerEvent<HTMLButtonElement>) => {
      suppressClickRef.current = false;
      if (!canWrite || picking || e.button !== 0) return;
      e.currentTarget.setPointerCapture?.(e.pointerId);
      pressRef.current = { id: ap.id, x: e.clientX, y: e.clientY, dragging: false };
    },
    onPointerMove: (e: PointerEvent<HTMLButtonElement>) => {
      const press = pressRef.current;
      if (!press || press.id !== ap.id) return;
      if (!press.dragging && Math.hypot(e.clientX - press.x, e.clientY - press.y) < DRAG_THRESHOLD_PX) return;
      press.dragging = true;
      setMoving({ id: ap.id, ...pctAt(e.clientX, e.clientY) });
    },
    onPointerUp: (e: PointerEvent<HTMLButtonElement>) => {
      const press = pressRef.current;
      pressRef.current = null;
      if (!press || press.id !== ap.id || !press.dragging) return;
      suppressClickRef.current = true;
      persist(ap, pctAt(e.clientX, e.clientY));
    },
    onPointerCancel: () => {
      pressRef.current = null;
      setMoving((m) => (m && m.id === ap.id ? null : m));
    },
    onClick: () => {
      if (suppressClickRef.current) {
        suppressClickRef.current = false;
        return;
      }
      onSelect(ap.id);
    },
    onKeyDown: (e: KeyboardEvent<HTMLButtonElement>) => {
      if (e.key === 'Delete') {
        if (!canWrite) return;
        e.preventDefault();
        onDelete(ap);
        return;
      }
      const dir = ARROW_DIRECTIONS[e.key];
      if (!dir || !canWrite) return;
      e.preventDefault();
      const base = positionOf(ap);
      if (!base) return;
      const step = e.shiftKey ? NUDGE_STEP_LARGE : NUDGE_STEP;
      setMoving({ id: ap.id, x: clamp01(base.x + dir[0] * step), y: clamp01(base.y + dir[1] * step) });
    },
    onKeyUp: (e: KeyboardEvent<HTMLButtonElement>) => {
      if (!ARROW_DIRECTIONS[e.key] || !moving || moving.id !== ap.id) return;
      persist(ap, { x: moving.x, y: moving.y });
    },
  });

  const layerClass = ['ap-layer'];
  if (picking) layerClass.push('is-picking');

  return (
    <div className="ap-floor">
      <img
        ref={imgRef}
        className="ap-floor-image"
        src={floorImageUrl(floor.id, cacheKey)}
        alt={`Floor plan of ${floor.name}`}
        draggable={false}
        onLoad={(e) => {
          const img = e.currentTarget;
          setShown({ w: img.clientWidth, h: img.clientHeight });
          if (img.naturalWidth > 0 && img.naturalHeight > 0) {
            onImageLoad({ width: img.naturalWidth, height: img.naturalHeight });
          }
        }}
      />
      {view === 'coverage' && scale && shown.w > 0 && (
        <CoverageCanvas width={shown.w} height={shown.h} emitters={emitters} scale={scale} n={n} />
      )}
      {view === 'channels' && conflicts.length > 0 && (
        <svg className="ap-conflict-lines" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          {conflicts.map((c) => {
            const a = positionOf(c.a);
            const b = positionOf(c.b);
            if (!a || !b) return null;
            return (
              <line
                key={`${c.a.id}-${c.b.id}`}
                x1={a.x * 100}
                y1={a.y * 100}
                x2={b.x * 100}
                y2={b.y * 100}
                vectorEffect="non-scaling-stroke"
              />
            );
          })}
        </svg>
      )}
      {scalePoints.length > 0 && <ScaleMarks points={scalePoints} />}
      <div
        className={layerClass.join(' ')}
        onClick={(e) => {
          if (e.target !== e.currentTarget) return;
          if (picking) onPick(pctAt(e.clientX, e.clientY));
          else onSelect(null);
        }}
        onDragOver={(e) => {
          if (!canWrite || !e.dataTransfer.types.includes(AP_DRAG_TYPE)) return;
          e.preventDefault();
          e.dataTransfer.dropEffect = 'move';
        }}
        onDrop={(e) => {
          const apId = Number(e.dataTransfer.getData(AP_DRAG_TYPE));
          if (!canWrite || !Number.isInteger(apId) || apId <= 0) return;
          e.preventDefault();
          onDropAp(apId, pctAt(e.clientX, e.clientY));
        }}
      >
        {placed.map((ap) => {
          const pos = positionOf(ap) as Point;
          const { channel, off } = radioMark(ap.radios, band);
          return (
            <ApIcon
              key={ap.id}
              ap={ap}
              x={pos.x}
              y={pos.y}
              shownWidth={shown.w}
              band={band}
              channel={channel}
              off={off}
              fill={view === 'channels' && channel != null ? channelFill.get(channel) : undefined}
              selected={ap.id === selectedId}
              draggable={canWrite && !picking}
              dragging={moving?.id === ap.id}
              handlers={iconHandlers(ap)}
            />
          );
        })}
      </div>
    </div>
  );
}

function ApIcon({
  ap,
  x,
  y,
  shownWidth,
  band,
  channel,
  off,
  fill,
  selected,
  draggable,
  dragging,
  handlers,
}: {
  ap: ApPlacement;
  x: number;
  y: number;
  /** Displayed width of the image (px), 0 until it is known. */
  shownWidth: number;
  band: ApBand;
  channel: number | null;
  /** The band's planned radio is off. */
  off: boolean;
  fill: string | undefined;
  selected: boolean;
  draggable: boolean;
  dragging: boolean;
  handlers: IconHandlers;
}) {
  const cls = ['ap-icon'];
  if (selected) cls.push('is-selected');
  if (draggable) cls.push('is-draggable');
  if (dragging) cls.push('is-dragging');
  if (ap.needs_review) cls.push('is-new');
  const style = {
    left: `${(x * 100).toFixed(3)}%`,
    top: `${(y * 100).toFixed(3)}%`,
    '--ap-ring': statusColor(ap.status),
    ...(fill ? { '--ap-fill': fill } : {}),
    // Room for the name on each side: it shifts inward near an edge of the image.
    ...(shownWidth > 0
      ? { '--ap-left': `${(x * shownWidth).toFixed(1)}px`, '--ap-right': `${((1 - x) * shownWidth).toFixed(1)}px` }
      : {}),
  } as CSSProperties;
  return (
    <button
      type="button"
      className={cls.join(' ')}
      style={style}
      title={apTooltip(ap, band)}
      aria-label={`${ap.name}, ${apStatusText(ap.status)}${channel != null ? `, channel ${channel}` : ''}${off ? `, ${BAND_LABELS[band]} off` : ''}${ap.locked ? ', locked' : ''}${ap.needs_review ? ', new from Meraki, check its location' : ''}`}
      aria-pressed={selected}
      data-ap-id={ap.id}
      {...handlers}
    >
      <span className="ap-icon-dot" aria-hidden="true" />
      {channel != null && (
        <span className="ap-icon-channel" aria-hidden="true">
          {channel}
        </span>
      )}
      {off && (
        <span className="ap-icon-channel is-off" aria-hidden="true">
          off
        </span>
      )}
      {ap.needs_review && (
        <span className="ap-icon-new" aria-hidden="true">
          New
        </span>
      )}
      {ap.locked && (
        <svg className="ap-icon-lock" viewBox="0 0 24 24" aria-hidden="true">
          <rect x="5" y="11" width="14" height="10" rx="2" />
          <path d="M8 11V7a4 4 0 0 1 8 0v4" />
        </svg>
      )}
      <span className="ap-icon-label" aria-hidden="true">
        {ap.name}
      </span>
    </button>
  );
}

function ScaleMarks({ points }: { points: readonly Point[] }) {
  const [a, b] = points;
  return (
    <>
      {a && b && (
        <svg className="ap-scale-line" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          <line x1={a.x * 100} y1={a.y * 100} x2={b.x * 100} y2={b.y * 100} vectorEffect="non-scaling-stroke" />
        </svg>
      )}
      {points.map((p, i) => (
        <span
          key={i}
          className="ap-scale-point"
          style={{ left: `${(p.x * 100).toFixed(3)}%`, top: `${(p.y * 100).toFixed(3)}%` }}
          aria-hidden="true"
        />
      ))}
    </>
  );
}
