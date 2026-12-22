// PNG export of a chart: the saved bytes are a real PNG on the page background, an empty or
// failed render is refused, and the file name is safe.
import { describe, expect, it, vi } from 'vitest';

import { chartPngBlob, downloadChartPng, type ImageChart } from './chartImage';

// 1x1 PNG padded with a text chunk so it passes the size floor like a drawn chart does.
function pngDataUrl(extraBytes: number): string {
  const head = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
  const bytes = new Uint8Array(head.length + extraBytes).fill(7);
  bytes.set(head);
  let bin = '';
  bytes.forEach((b) => { bin += String.fromCharCode(b); });
  return `data:image/png;base64,${btoa(bin)}`;
}

describe('chartPngBlob', () => {
  it('returns PNG bytes drawn on the given background at twice the size', async () => {
    const getDataURL = vi.fn(() => pngDataUrl(500));
    const blob = chartPngBlob({ getDataURL } as ImageChart, '#101010');
    expect(getDataURL).toHaveBeenCalledWith({ type: 'png', pixelRatio: 2, backgroundColor: '#101010' });
    expect(blob.type).toBe('image/png');
    expect(blob.size).toBe(508);
    const head = new Uint8Array(await blob.arrayBuffer()).slice(0, 4);
    expect(Array.from(head)).toEqual([0x89, 0x50, 0x4e, 0x47]);
  });

  it('refuses a chart that drew nothing', () => {
    expect(() => chartPngBlob({ getDataURL: () => '' }, '#fff')).toThrow(/no image/);
    expect(() => chartPngBlob({ getDataURL: () => pngDataUrl(10) }, '#fff')).toThrow(/no image/);
  });
});

describe('downloadChartPng', () => {
  it('saves under a safe .png name', () => {
    const link = { href: '', download: '', style: {}, click: vi.fn(), remove: vi.fn() };
    vi.stubGlobal('document', {
      createElement: () => link,
      body: { appendChild: vi.fn() },
      documentElement: {},
    });
    vi.stubGlobal('getComputedStyle', () => ({ getPropertyValue: () => '#202020' }));
    vi.stubGlobal('URL', { createObjectURL: () => 'blob:x', revokeObjectURL: vi.fn() });
    downloadChartPng({ getDataURL: () => pngDataUrl(500) }, 'CPU / edge sw1');
    expect(link.download).toBe('CPU-edge-sw1.png');
    expect(link.click).toHaveBeenCalledOnce();
    vi.unstubAllGlobals();
  });
});
