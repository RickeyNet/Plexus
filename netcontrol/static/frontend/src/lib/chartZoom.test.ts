import { describe, expect, it } from 'vitest';
import { ZOOM_TOOLBOX, keepZoom, outerRange, zoomComponent, zoomRangeFrom } from './chartZoom';

const OUTER: [number, number] = [1_000_000, 2_000_000];

describe('zoomRangeFrom', () => {
  it('reads a zoomed range inside the outer range', () => {
    expect(zoomRangeFrom([{ startValue: 1_200_000, endValue: 1_400_000 }], OUTER)).toEqual([1_200_000, 1_400_000]);
  });
  it('clamps a drag that runs past the outer range', () => {
    expect(zoomRangeFrom([{ startValue: 900_000, endValue: 1_500_000 }], OUTER)).toEqual([1_000_000, 1_500_000]);
  });
  it('treats the whole outer range as no zoom (reset)', () => {
    expect(zoomRangeFrom([{ startValue: 1_000_000, endValue: 2_000_000 }], OUTER)).toBeNull();
    expect(zoomRangeFrom([{ startValue: 0, endValue: 9_000_000 }], OUTER)).toBeNull();
  });
  it('ignores a tiny drag and a missing option', () => {
    expect(zoomRangeFrom([{ startValue: 1_500_000, endValue: 1_500_200 }], OUTER)).toBeNull();
    expect(zoomRangeFrom(undefined, OUTER)).toBeNull();
    expect(zoomRangeFrom([{}], OUTER)).toBeNull();
  });
});

describe('zoomComponent', () => {
  it('shows the whole axis with no zoom and the range with one', () => {
    expect(zoomComponent(null)[0]).toMatchObject({ start: 0, end: 100 });
    expect(zoomComponent([5, 9])[0]).toMatchObject({ startValue: 5, endValue: 9 });
  });
});

describe('outerRange / keepZoom', () => {
  it('prefers the fixed window over the data span', () => {
    expect(outerRange(OUTER, [1, 2])).toEqual(OUTER);
    expect(outerRange(undefined, [5_000, 9_000, NaN])).toEqual([5_000, 9_000]);
    expect(outerRange(undefined, [])).toBeNull();
  });
  it('keeps a zoom across a refresh that keeps the outer range', () => {
    expect(keepZoom([1_200_000, 1_400_000], OUTER)).toEqual([1_200_000, 1_400_000]);
  });
  it('drops a zoom when the page picks a new range that excludes it', () => {
    expect(keepZoom([1_200_000, 1_400_000], [3_000_000, 4_000_000])).toBeNull();
  });
  it('clamps a zoom to a narrowed outer range', () => {
    expect(keepZoom([1_200_000, 1_900_000], [1_000_000, 1_500_000])).toEqual([1_200_000, 1_500_000]);
  });
});

describe('ZOOM_TOOLBOX', () => {
  it('stays shown (echarts builds the drag-select handler only for a shown toolbox) but draws nothing', () => {
    expect(ZOOM_TOOLBOX.show).toBe(true);
    expect(ZOOM_TOOLBOX.itemSize).toBe(0);
    expect(ZOOM_TOOLBOX.feature.dataZoom.title).toEqual({ zoom: '', back: '' });
  });
});
