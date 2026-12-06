import { afterEach, describe, expect, it, vi } from 'vitest';

import { initStaticStarfield } from './spaceStarfield';

// The tests run without a DOM: stand-ins for the few globals the starfield reads.
function stubBrowser(width: number, height: number) {
  const win = Object.assign(new EventTarget(), { innerWidth: width, innerHeight: height });
  vi.stubGlobal('window', win);
  vi.stubGlobal('document', { documentElement: {} });
  vi.stubGlobal('getComputedStyle', () => ({ getPropertyValue: () => '' }));
  vi.stubGlobal(
    'MutationObserver',
    class {
      observe() {}
      disconnect() {}
    },
  );
  return win;
}

/** A canvas whose 2D context records where each star is drawn. */
function recordingCanvas() {
  const drawn: { x: number; y: number }[] = [];
  const canvas = { width: 0, height: 0, offsetWidth: 0, offsetHeight: 0, getContext: () => ctx };
  const ctx = {
    canvas,
    clearRect: () => {
      drawn.length = 0;
    },
    beginPath: () => {},
    arc: (x: number, y: number) => {
      drawn.push({ x, y });
    },
    fill: () => {},
    fillStyle: '',
  };
  return { canvas: canvas as unknown as HTMLCanvasElement, drawn };
}

describe('initStaticStarfield', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('keeps every star at the same place of the canvas when the window is resized', () => {
    const win = stubBrowser(1000, 500);
    const { canvas, drawn } = recordingCanvas();
    const stop = initStaticStarfield({ canvas, baseCount: 20 });
    const before = drawn.map((p) => ({ x: p.x / 1000, y: p.y / 500 }));
    expect(before).toHaveLength(20);

    win.innerWidth = 400;
    win.innerHeight = 800;
    win.dispatchEvent(new Event('resize'));

    expect(canvas.width).toBe(400);
    expect(drawn).toHaveLength(20);
    drawn.forEach((p, i) => {
      expect(p.x / 400).toBeCloseTo(before[i].x, 10);
      expect(p.y / 800).toBeCloseTo(before[i].y, 10);
    });
    stop();
  });
});
