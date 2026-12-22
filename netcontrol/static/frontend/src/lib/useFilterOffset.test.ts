import { describe, expect, it } from 'vitest';

import { parsePageOffset } from './useFilterOffset';

// Paged lists reset their offset through useFilterOffset (or its URL form,
// useFilterOffsetParam) rather than an inline prev-value guard or a reset in
// every filter handler.
describe('offset reset in the source', () => {
  const sources = Object.entries(
    import.meta.glob<string>(
      [
        '../pages/Hardware/ChangesTab.tsx',
        '../pages/Hardware/ComponentsTab.tsx',
        '../pages/Monitoring/SecurityTab.tsx',
        '../components/ChangelogPanel.tsx',
        '../pages/Monitoring/AlertsTab.tsx',
        '../pages/Monitoring/DevicesTab.tsx',
      ],
      { query: '?raw', import: 'default', eager: true },
    ),
  );

  it('use useFilterOffset', () => {
    expect(sources).toHaveLength(6);
    for (const [file, text] of sources) {
      expect(text, file).toMatch(/useFilterOffset(Param)?\(/);
      expect(text, file).not.toMatch(/setPrevKey|setOffset\(0\)/);
    }
  });
});

describe('parsePageOffset', () => {
  it('reads a whole number above 0 and nothing else', () => {
    expect(parsePageOffset('400')).toBe(400);
    expect(parsePageOffset('0')).toBeNull();
    expect(parsePageOffset('-1')).toBeNull();
    expect(parsePageOffset('1e3')).toBeNull();
    expect(parsePageOffset(null)).toBeNull();
  });
});
