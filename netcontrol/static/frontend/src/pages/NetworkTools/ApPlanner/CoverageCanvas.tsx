import { useEffect, useRef } from 'react';

import { themeColorReader, useThemeName, withAlpha } from '@/lib/themeColors';

import {
  COVERAGE_BANDS,
  coverageBandIndex,
  coverageCanvasColor,
  coverageGrid,
  type Emitter,
  type FloorScale,
} from './planning';

/** Grid cell size on the displayed image (px): coarse enough to draw fast, fine enough to read. */
const CELL_PX = 5;
const FILL_ALPHA = 0.45;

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
    if (!emitters.length || w < 1 || h < 1) return;
    const cols = Math.ceil(w / CELL_PX);
    const rows = Math.ceil(h / CELL_PX);
    const grid = coverageGrid(emitters, { cols, rows, scale, n });
    const read = themeColorReader();
    const colors = COVERAGE_BANDS.map((b) => withAlpha(coverageCanvasColor(b.tokens, read), FILL_ALPHA));
    const cw = w / cols;
    const ch = h / rows;
    for (let j = 0; j < rows; j += 1) {
      for (let i = 0; i < cols; i += 1) {
        const band = coverageBandIndex(grid[j * cols + i]);
        if (band < 0) continue;
        ctx.fillStyle = colors[band];
        ctx.fillRect(i * cw, j * ch, Math.ceil(cw), Math.ceil(ch));
      }
    }
  }, [w, h, emitters, scale, n, theme]);

  return <canvas ref={ref} className="ap-coverage" width={w} height={h} aria-hidden="true" />;
}
