import { useEffect, useRef } from 'react';

import { themeColorReader, useThemeName } from '@/lib/themeColors';

import { coverageFillColors, type Emitter, type FloorScale, paintCoverage } from './planning';

/** Grid cell size on the displayed image (px): coarse enough to draw fast, fine enough to read. */
const CELL_PX = 5;

interface Props {
  /** Displayed image size (px). */
  width: number;
  height: number;
  emitters: readonly Emitter[];
  scale: FloorScale;
  /** Path-loss exponent of the chosen environment. */
  n: number;
}

/**
 * The coverage estimate over the floor image: each grid cell colored by the
 * strongest modeled signal of the planned radios (COVERAGE_BANDS), nothing
 * below the weakest band. Redrawn when the APs, the size or the theme change.
 * An exported map paints the same cells (paintCoverage in planning.ts).
 */
export function CoverageCanvas({ width, height, emitters, scale, n }: Props) {
  const ref = useRef<HTMLCanvasElement | null>(null);
  const theme = useThemeName();
  const w = Math.max(0, Math.round(width));
  const h = Math.max(0, Math.round(height));

  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx) return;
    ctx.clearRect(0, 0, w, h);
    paintCoverage(ctx, emitters, { width: w, height: h, cellPx: CELL_PX, scale, n, colors: coverageFillColors(themeColorReader()) });
  }, [w, h, emitters, scale, n, theme]);

  return <canvas ref={ref} className="ap-coverage" width={w} height={h} aria-hidden="true" />;
}
