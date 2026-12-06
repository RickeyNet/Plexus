import { describe, expect, it } from 'vitest';

import { positionBounds } from './exporters';

describe('positionBounds', () => {
  it('frames every placed node', () => {
    expect(positionBounds([{ x: -40, y: 10 }, { x: 120, y: -5 }, { x: 0, y: 300 }])).toEqual({
      minX: -40,
      minY: -5,
      maxX: 120,
      maxY: 300,
    });
  });

  it('leaves out a node with a non-finite coordinate', () => {
    expect(positionBounds([{ x: 10, y: 20 }, { x: Number.NaN, y: 500 }, { x: 30, y: Infinity }, { x: 50, y: 60 }])).toEqual({
      minX: 10,
      minY: 20,
      maxX: 50,
      maxY: 60,
    });
  });

  it('gives null when no node has a usable position', () => {
    expect(positionBounds([])).toBeNull();
    expect(positionBounds([{ x: Number.NaN, y: Number.NaN }])).toBeNull();
  });
});
