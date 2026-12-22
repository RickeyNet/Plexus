import { describe, expect, it } from 'vitest';

import { clamp01, pointToPct } from './floorImage';

describe('pointToPct', () => {
  const rect = { left: 100, top: 50, width: 400, height: 200 };

  it('gives the pointer as 0..1 of the displayed image', () => {
    expect(pointToPct(300, 150, rect)).toEqual({ x: 0.5, y: 0.5 });
    expect(pointToPct(100, 50, rect)).toEqual({ x: 0, y: 0 });
  });

  it('clamps a pointer outside the image to its edge', () => {
    expect(pointToPct(0, 1000, rect)).toEqual({ x: 0, y: 1 });
    expect(clamp01(-0.2)).toBe(0);
    expect(clamp01(1.5)).toBe(1);
  });

  it('answers the origin for an image not laid out yet', () => {
    expect(pointToPct(300, 150, { left: 0, top: 0, width: 0, height: 0 })).toEqual({ x: 0, y: 0 });
  });
});
