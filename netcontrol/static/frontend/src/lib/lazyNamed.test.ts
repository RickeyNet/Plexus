import { describe, expect, it, vi } from 'vitest';

import { lazyNamed, namedDefault } from './lazyNamed';

function Tab() {
  return null;
}

describe('namedDefault', () => {
  it('reshapes the named export into the default React.lazy wants', () => {
    expect(namedDefault({ Tab, other: 1 }, 'Tab')).toEqual({ default: Tab });
  });

  it('names the export a module lacks', () => {
    expect(() => namedDefault({ Tab }, 'RenamedTab')).toThrow('Lazy module has no export named "RenamedTab"');
  });
});

describe('lazyNamed', () => {
  it('does not load the module until the component renders', () => {
    const load = vi.fn(async () => ({ Tab }));
    const Lazy = lazyNamed(load, 'Tab');
    expect(load).not.toHaveBeenCalled();
    expect((Lazy as unknown as { $$typeof: symbol }).$$typeof).toBe(Symbol.for('react.lazy'));
  });
});

// The pages with lazy tabs build them through lazyNamed, not a hand-written
// `lazy(() => import(...).then(...))` each.
describe('lazy tabs in the source', () => {
  const sources = Object.entries(
    import.meta.glob<string>(
      [
        '../pages/Monitoring/Monitoring.tsx',
        '../pages/Monitoring/ConfigureTab.tsx',
        '../pages/Jobs/Jobs.tsx',
        '../pages/CloudVisibility/CloudVisibility.tsx',
        '../pages/Configuration/Configuration.tsx',
        '../pages/DeviceDetail/DeviceDetail.tsx',
      ],
      { query: '?raw', import: 'default', eager: true },
    ),
  );

  it('found the pages', () => {
    expect(sources).toHaveLength(6);
  });

  it('use lazyNamed', () => {
    for (const [file, text] of sources) {
      expect(text, file).toContain('lazyNamed(');
      expect(text, file).not.toMatch(/\blazy\(\s*\(\)\s*=>\s*import\(/);
    }
  });
});
