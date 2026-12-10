// Shared by the floor-plan canvases (Floor Plans device pins, Network Tools
// AP Planner): positions are 0..1 of the displayed image, so percentage
// positioning survives any scaling the browser does, and the image URL is
// cache-busted when the floor's image changes. loadImage loads a drawing
// off-screen for a canvas (the AP planner's map export).
import { useEffect, useRef, useState } from 'react';

export function clamp01(v: number): number {
  return Math.max(0, Math.min(1, v));
}

/** A pointer position as 0..1 of `rect` (the displayed image), clamped to it. */
export function pointToPct(
  clientX: number,
  clientY: number,
  rect: { left: number; top: number; width: number; height: number },
): { x: number; y: number } {
  if (!(rect.width > 0) || !(rect.height > 0)) return { x: 0, y: 0 };
  return { x: clamp01((clientX - rect.left) / rect.width), y: clamp01((clientY - rect.top) / rect.height) };
}

/**
 * Loads an image off-screen, for drawing on a canvas (the AP planner's map
 * export); rejects when it does not load. Same-origin, so the canvas stays
 * readable (not tainted) after the image is drawn on it.
 */
export function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.decoding = 'async';
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error('The image did not load.'));
    img.src = src;
  });
}

/**
 * A cache-busting key for the floor's image URL: a fresh upload shows without
 * disregarding the cache for unrelated requests. Regenerated in an effect
 * (Date.now() is impure and cannot run during render); the identity guard
 * keeps the mount-time key so the image is not fetched twice on first render.
 */
export function useFloorImageCacheKey(floorId: number, imageFilename: string | null | undefined): number {
  const [cacheKey, setCacheKey] = useState(() => Date.now());
  const identityRef = useRef<string | null>(null);
  useEffect(() => {
    const identity = `${floorId}:${imageFilename ?? ''}`;
    if (identityRef.current !== null && identityRef.current !== identity) {
      setCacheKey(Date.now());
    }
    identityRef.current = identity;
  }, [floorId, imageFilename]);
  return cacheKey;
}
