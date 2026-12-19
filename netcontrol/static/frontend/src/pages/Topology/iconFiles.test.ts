import { describe, expect, it } from 'vitest';

// vis-network sizes a node image from the file's own width and height. An SVG
// that has only a viewBox has no size of its own: Firefox gives it a 2:1 default
// (twice as wide as tall), so the icon was stretched and clipped to the node
// circle, drawing a tall, thin shield (measured: a firewall 20x45 px at zoom 1
// instead of 40x45). Chromium happens to give 1:1, which hid the fault.
const ICONS = import.meta.glob<string>('../../../../img/topo/*.svg', {
  query: '?raw',
  import: 'default',
  eager: true,
});

describe('topology icon files', () => {
  const files = Object.keys(ICONS);

  it('finds the icons', () => {
    expect(files.length).toBeGreaterThanOrEqual(10);
  });

  it.each(files)('%s states a size that matches its viewBox', (file) => {
    const root = /<svg\b[^>]*>/.exec(ICONS[file])?.[0] ?? '';
    const num = (name: string) => Number(new RegExp(`\\s${name}="([\\d.]+)"`).exec(root)?.[1]);
    const box = /viewBox="[\d.-]+ [\d.-]+ ([\d.]+) ([\d.]+)"/.exec(root);
    expect(box).not.toBeNull();
    expect(num('width')).toBeGreaterThan(0);
    expect(num('height')).toBeGreaterThan(0);
    expect(num('width') / num('height')).toBeCloseTo(Number(box![1]) / Number(box![2]), 3);
  });
});
